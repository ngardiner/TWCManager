# Forecast helpers shared by Pricing modules that offer the Forecasting
# capability. A forecast is a list of slots in time order, each
# {"timestamp": aware datetime, "importPrice": float, ...}.
from datetime import datetime, time, timedelta
from math import isclose

from TWCManager.Logging.LoggerFactory import LoggerFactory

logger = LoggerFactory.get_logger("Forecast", "Pricing")


def _cutoffTimestamp(localCutoff, tz):
    early, late = sorted(
        int(localCutoff.replace(tzinfo=tz, fold=fold).timestamp()) for fold in (0, 1)
    )
    if early == late:
        return early

    def localAt(stamp):
        return datetime.fromtimestamp(stamp, tz).replace(tzinfo=None)

    if localAt(early) == localCutoff:
        return early  # A repeated cutoff ends at its first occurrence.
    # A skipped cutoff falls at the first instant after the forward jump.
    while late - early > 1:
        mid = (early + late) // 2
        if localAt(mid) < localCutoff:
            early = mid
        else:
            late = mid
    return late


def _wholeSlots(hours, slotMinutes):
    if not 0 < hours <= 24 or slotMinutes <= 0:
        return None
    slots = hours * 60 / slotMinutes
    size = round(slots)
    return size if size > 0 and isclose(slots, size, rel_tol=0, abs_tol=1e-9) else None


def cheapestWindow(
    forecast, numHours, startHour=None, endHour=None, slotMinutes=30, tz=None
):
    """The cheapest run of numHours of contiguous slots, starting no earlier
    than startHour and, with endHour, finished by endHour (local hours in tz;
    None is the host's zone). Returns {startHour, startTimestamp, avgPrice,
    totalCost} or None. Ties keep the earliest."""
    size = _wholeSlots(numHours, slotMinutes)
    if not forecast or size is None:
        return None

    slot = timedelta(minutes=slotMinutes)
    best = None
    for i in range(len(forecast) - size + 1):
        window = forecast[i : i + size]
        localStarts = [e["timestamp"].astimezone(tz) for e in window]
        hours = [start.hour for start in localStarts]
        hour = hours[0]

        if startHour is not None:
            if endHour is None:
                allowed = hour >= startHour
            else:
                overnight = startHour > endHour
                if overnight:
                    allowed = all(h >= startHour or h < endHour for h in hours)
                else:
                    allowed = all(startHour <= h < endHour for h in hours)
                if allowed:
                    # Compare actual instants, including slots not aligned to a local hour.
                    cutoff = datetime.combine(
                        localStarts[0].date(), time()
                    ) + timedelta(
                        hours=endHour + (24 if overnight and hour >= startHour else 0)
                    )
                    finish = window[-1]["timestamp"].timestamp() + slot.total_seconds()
                    allowed = finish <= _cutoffTimestamp(cutoff, tz)
            if not allowed:
                continue

        # A missing slot breaks contiguity. Compared as instants: subtracting
        # two times in one zone ignores a DST change between them.
        if any(
            b["timestamp"].timestamp() - a["timestamp"].timestamp()
            != slot.total_seconds()
            for a, b in zip(window, window[1:])
        ):
            continue

        avg = sum(e["importPrice"] for e in window) / size
        if best is None or avg < best["avgPrice"]:
            best = {
                "startHour": hour,
                "startTimestamp": window[0]["timestamp"].isoformat(),
                "avgPrice": avg,
                "totalCost": avg * numHours,
            }
    return best


def priceRange(forecast):
    """(lowest, highest) import price, or None for an empty forecast."""
    if not forecast:
        return None
    prices = [entry["importPrice"] for entry in forecast]
    return min(prices), max(prices)


def windowActive(startTimestamp, hours, now):
    """1 while now falls in the window starting at startTimestamp (ISO 8601)."""
    if not startTimestamp:
        return 0
    delta = (now - datetime.fromisoformat(startTimestamp)).total_seconds()
    return 1 if 0 <= delta < hours * 3600 else 0


def serialise(forecast, hoursAhead, slotMinutes=30):
    """The first hoursAhead of the forecast, JSON-ready."""
    out = []
    for entry in forecast[: int(hoursAhead * 60 // slotMinutes)]:
        entry = dict(entry)
        entry["timestamp"] = entry["timestamp"].isoformat()
        out.append(entry)
    return out


def latchedWindow(previousStart, hours, now, search):
    """The cheapest window's start: the one already under way, if now is in
    it, else search()'s. A forecast only looks ahead, so once a window has
    begun a fresh search would find a later one and cut it short."""
    if windowActive(previousStart, hours, now):
        return previousStart
    best = search()
    return best["startTimestamp"] if best else None


class ForecastingPricing:
    """Base for Pricing modules with the Forecasting capability. It reads the
    module's config section and its cheapWindow, and gives policy the
    forecast attributes. A subclass supplies its prices, updateForecast() to
    refresh its forecast, and _forecast(), which returns (slots, now, tz)
    without blocking: policy reads these attributes on the main loop."""

    capabilities = {"AdvancePricing": True, "Forecasting": True}
    slotMinutes = 30
    status = False

    def __init__(self, master):
        self.master = master
        name = type(self).__name__
        self.configPricing = master.config.get("pricing", {}).get(
            name.replace("Pricing", ""), {}
        )
        window = self.configPricing.get("cheapWindow", {})
        self.cheapWindowHours = window.get("hours", 0)
        self.cheapWindowStartHour = window.get("startHour")
        self.cheapWindowEndHour = window.get("endHour")
        self._cheapStart = None
        self._warnedWindowDuration = False
        self.status = self.configPricing.get("enabled", False)
        if not self.status:
            master.releaseModule("lib.TWCManager.Pricing", name)

    def getCapabilities(self, capability):
        return self.capabilities.get(capability, False)

    @staticmethod
    def _known(price):
        # Absent, so policy's modules.* lookup falls back to an unresolved
        # reference instead of a number
        if price is None:
            raise AttributeError("price unknown")
        return price

    def getPriceForecast(self, hoursAhead=24):
        self.updateForecast()
        return serialise(self._forecast()[0], hoursAhead, self.slotMinutes)

    def getCheapestWindow(self, numHours, startHour=None, endHour=None):
        self.updateForecast()
        if _wholeSlots(numHours, self.slotMinutes) is None:
            raise ValueError(self._windowDurationMessage(numHours))
        forecast, _, tz = self._forecast()
        return cheapestWindow(
            forecast, numHours, startHour, endHour, self.slotMinutes, tz
        )

    @property
    def forecastMinPrice(self):
        return self._known((priceRange(self._forecast()[0]) or (None,))[0])

    @property
    def forecastMaxPrice(self):
        return self._known((priceRange(self._forecast()[0]) or (None, None))[1])

    @property
    def cheapWindowStart(self):
        if not self.cheapWindowHours or self.cheapWindowHours <= 0:
            return None
        forecast, now, tz = self._forecast()
        if forecast and _wholeSlots(self.cheapWindowHours, self.slotMinutes) is None:
            if not self._warnedWindowDuration:
                logger.warning(self._windowDurationMessage(self.cheapWindowHours))
                self._warnedWindowDuration = True
            self._cheapStart = None
            return None
        self._warnedWindowDuration = False
        self._cheapStart = latchedWindow(
            self._cheapStart,
            self.cheapWindowHours,
            now,
            lambda: cheapestWindow(
                forecast,
                self.cheapWindowHours,
                self.cheapWindowStartHour,
                self.cheapWindowEndHour,
                self.slotMinutes,
                tz,
            ),
        )
        return self._cheapStart

    def _windowDurationMessage(self, hours):
        return (
            f"{type(self).__name__}: cheapWindow.hours={hours} must be positive, "
            f"at most 24 hours, and span a whole number of {self.slotMinutes}-minute tariff slots."
        )

    @property
    def cheapWindowActive(self):
        start = self.cheapWindowStart
        return windowActive(start, self.cheapWindowHours, self._forecast()[1])
