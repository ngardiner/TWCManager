# One vehicle in the registry: identity (VIN, or an anonymous plug session),
# provider claims, observed/managed tier, attachments and a summary.
import logging
import math
import threading
import time
from typing import Any, Callable, Collection, Dict, List, Optional, Tuple, Union

from .Fields import (
    APPEARANCE,
    FEED_LAG,
    FIELDS,
    NOT_TRACKED,
    TELEMETRY_SOURCES,
    Observation,
)

logger = logging.getLogger(__name__.split(".")[0] + ".Vehicle.Registry")

HOME_AMPS_KEPT = 5
PACK_SPAN, PACK_KWH = 10, (20, 200)  # level points an estimate needs; believable kWh
# Believable amps for a car's own maximum: J1772's lowest pilot to the
# largest AC onboard charger, 80 A
MAX_AMPS = (6, 80)


def _number(value: Any, above: float = -math.inf) -> bool:
    # A finite number greater than above; a bool is no number here
    real = isinstance(value, (int, float)) and not isinstance(value, bool)
    return real and math.isfinite(value) and value > above


class Claim:
    def __init__(
        self,
        provider: str,
        canCommand: Union[bool, Callable[[], bool]],
        status: str = "",
        since: float = 0.0,
        keepsAlive: bool = True,
    ):
        self.provider = provider
        self.canCommand = canCommand
        self.status = status
        self.since = since
        # False for a speculative claim (an unproven BLE key): it must not
        # keep an unseen car in the registry past the forget window.
        self.keepsAlive = keepsAlive

    @property
    def commands(self) -> bool:
        c = self.canCommand
        if not callable(c):
            return bool(c)
        try:
            return bool(c())
        except Exception:
            logger.debug("Claim %s canCommand raised; counted as False", self.provider)
            return False


class Vehicle:
    # Telemetry (an external module such as TeslaMate) is the sync source
    # while its latest "state" observation is younger than this. Age is
    # liveness-aware: on a connected, healthy feed a car that has sent
    # nothing for hours (asleep) stays telemetry-sourced.
    SYNC_TIMEOUT = 60 * 60

    def __init__(
        self,
        key: str,
        vin: Optional[str],
        registry,
        clock: Callable[[], float] = time.time,
        userAsserted: bool = False,
    ):
        self.key = key
        self.vin = vin
        self.isAnonymous = vin is None
        self.userAsserted = userAsserted
        self._registry = registry
        self._clock = clock
        now = clock()
        self.firstSeen = now
        self.lastSeen = now
        self.lastSeenSource = "created"
        # The last observation of any kind, a pushed unseen one included
        self.lastObservedAt = now
        # Billed requests made for this car (TeslaAPI's Fleet slot)
        self.paidRequests = 0
        # Leaf lock: guards claims, attachments, marks and lastSeen only.
        self._lock = threading.Lock()
        # Leaf lock for the field tables. Not reentrant: nothing may call
        # back into the vehicle or take another lock while it is held.
        self._fieldLock = threading.Lock()
        self._latest: Dict[str, Observation] = {}
        self._writes: Dict[str, Observation] = {}
        # Each source's own latest observation per field, so a report-on-change
        # feed can vouch for a field another source observed after it.
        self._bySource: Dict[str, Dict[str, Observation]] = {}
        self._claims: Dict[str, Claim] = {}
        self._attachments: Dict[str, Any] = {}
        # Presence events by name: the newest time each was seen, in memory
        self._marks: Dict[str, float] = {}
        # The amps the last few plug-ins at home began at, when the last of
        # them began, and the amps the car keeps for home now
        self._home: Dict[str, Any] = {"amps": [], "since": -math.inf, "held": None}
        # The pack's kWh learned from charging; the session's first energy and
        # level, its plug event, the pack learned before it and the latest
        # (energy, level)
        self.packKWh: Optional[float] = None
        # The car's own AC maximum (amps) as last seen: its charger is fixed,
        # and a car waiting on an idle pilot does not show it
        self.maxAmps: Optional[float] = None
        self._session: Optional[tuple] = None

    # Fields

    def _store(
        self,
        table: Dict[str, Observation],
        field: str,
        value: Any,
        source: str,
        at: Optional[float],
        bySource: bool = False,
        seen: bool = True,
    ) -> Observation:
        if field not in FIELDS:
            raise KeyError(field)
        # The clock is read under the lock so stored order matches stamp
        # order. An older stamp never displaces a newer one (equal replaces);
        # the entry that stays is returned. bySource keeps the same rule per
        # source.
        with self._fieldLock:
            obs = Observation(value, source, self._clock() if at is None else at, seen)
            if bySource:
                mine = self._bySource.setdefault(field, {})
                prev = mine.get(source)
                if prev is None or obs.at >= prev.at:
                    mine[source] = obs
            old = table.get(field)
            if old is not None and obs.at < old.at:
                return old
            table[field] = obs
            return obs

    def observe(
        self,
        field: str,
        value: Any,
        source: str,
        at: Optional[float] = None,
        seen: bool = True,
    ) -> Observation:
        hook = getattr(self._registry, "onObserve", None)
        prior = self.reported(field).get(source) if hook is not None else None
        obs = self._store(self._latest, field, value, source, at, True, seen)
        self.lastObservedAt = self._clock()
        if seen:
            with self._lock:
                # A future stamp must not push lastSeen ahead of now.
                at = min(obs.at, self._clock())
                if at >= self.lastSeen:
                    self.lastSeen = at
                    self.lastSeenSource = obs.source
        if hook is not None:
            # The incoming reading, not the kept one: an older stamp is stored
            # per source but loses the field's latest
            mine = self.reported(field).get(source)
            if mine is not prior:
                try:
                    hook(self, field, mine, prior)
                except Exception:
                    logger.exception("Observe hook failed")
        return obs

    def mark(self, name: str, at: float) -> None:
        with self._lock:
            self._marks[name] = max(at, self._marks.get(name, float("-inf")))

    def markAt(self, name: str) -> float:
        with self._lock:
            return self._marks.get(name, float("-inf"))

    def noteHomeAmps(self, amps: Any, since: float) -> bool:
        # The amps a plug-in at home began at, once per plug-in: since, when
        # it began, must be newer than the last one's
        with self._lock:
            home = self._home
            if not _number(amps, 0) or since <= home["since"]:
                return False
            home["amps"], home["since"] = (home["amps"] + [amps])[
                -HOME_AMPS_KEPT:
            ], since
        return True

    def noteHomeHeld(self, amps: Any) -> bool:
        # The amps the car now keeps for home, which its next plug-in here
        # begins at; True when that changed
        with self._lock:
            changed = _number(amps, 0) and amps != self._home["held"]
            self._home["held"] = amps if changed else self._home["held"]
        return changed

    def notePack(self, energy: Any, level: Any, since: float) -> bool:
        # Battery kWh added over the rise in level since the session began;
        # True when the pack moved a whole kWh. A plug event (since), the
        # counter's reset or a fall in level begins a session
        if not (_number(energy) and _number(level)):
            return False
        with self._lock:
            old = self.packKWh
            e0, l0, at, prior, last = self._session or (0, 0, None, old, (0, 0))
            if at != since or energy < last[0] or level < last[1]:
                e0, l0, prior = energy, level, old
            self._session = (e0, l0, since, prior, (energy, level))
            if energy <= last[0] or level - l0 < PACK_SPAN:
                return False
            # Levels are whole points, so the rise may be one less: err high
            kWh = (energy - e0) / (level - l0 - 1) * 100
            if not PACK_KWH[0] <= kWh <= PACK_KWH[1]:
                return False
            # Each session moves the pack a quarter of the way to its own
            pack = self.packKWh = kWh if prior is None else (3 * prior + kWh) / 4
        return round(pack) != round(old or 0)

    def pack(self) -> Optional[float]:
        # The pack's kWh as the car reports it, else as learned from charging
        kWh = self.value("nominalPackKWh")
        sane = _number(kWh) and PACK_KWH[0] <= kWh <= PACK_KWH[1]
        return kWh if sane else self.packKWh

    def homeAmps(self) -> dict:
        # {"amps": the plug-ins' amps, oldest first, "since", "held"}, as
        # saved: no plug-in yet is a since of None, which JSON can hold
        with self._lock:
            amps, since, held = (
                list(self._home["amps"]),
                self._home["since"],
                self._home["held"],
            )
        return {"amps": amps, "since": since if _number(since) else None, "held": held}

    def restoreHomeAmps(self, state: Any) -> None:
        # A saved blob, unreadable parts dropped
        state = state if isinstance(state, dict) else {}
        amps, since, held = state.get("amps"), state.get("since"), state.get("held")
        amps = [a for a in amps if _number(a, 0)] if isinstance(amps, list) else []
        since = since if _number(since) else -math.inf
        held = held if _number(held, 0) else None
        with self._lock:
            self._home = {"amps": amps[-HOME_AMPS_KEPT:], "since": since, "held": held}

    def latest(self, field: str) -> Optional[Observation]:
        with self._fieldLock:
            return self._latest.get(field)

    def reported(self, field: str) -> Dict[str, Observation]:
        """Each source's own latest observation of field."""
        with self._fieldLock:
            return dict(self._bySource.get(field, {}))

    def lastWrite(self, field: str) -> Optional[Observation]:
        with self._fieldLock:
            return self._writes.get(field)

    def snapshot(self) -> Dict[str, Observation]:
        with self._fieldLock:
            return dict(self._latest)

    def latestFrom(
        self, field: str, exclude: Collection[str] = ()
    ) -> Optional[Observation]:
        """The newest observation of field from a source not in exclude."""
        latest = self.latest(field)
        if latest is None or latest.source not in exclude:
            return latest
        best = None
        for source, obs in self.reported(field).items():
            if source not in exclude and (best is None or obs.at > best.at):
                best = obs
        return best

    def believed(
        self, field: str, exclude: Collection[str] = ()
    ) -> Optional[Observation]:
        """The value to act on: a read strictly newer than our last write,
        else our last write, else the read."""
        obs = self.latestFrom(field, exclude)
        write = self.lastWrite(field)
        if obs is not None and (write is None or obs.at > write.at):
            return obs
        return write if write is not None else obs

    def _liveAt(
        self, field: str, obs: Optional[Observation], exclude: Collection[str] = ()
    ) -> Any:
        # As sourceLiveAt for obs's source: NOT_TRACKED (no liveness) or None
        # (not live), unless a live feed that reported field vouches for it:
        # then the newest time one did
        if obs is None or self._registry is None:
            return NOT_TRACKED
        live = self._registry.sourceLiveAt(obs.source, self)
        # A report-on-change feed sends nothing while a value holds, so a
        # healthy feed that has reported this field vouches for it even after
        # another source observed it, whatever value that source saw: the
        # feed would have reported a change. Requiring equal values made a
        # parked car whose cloud lat differs from TeslaMate's in the last
        # digit cost a paid read per window after one feed outage.
        for source in self.reported(field):
            if source == obs.source or source in exclude:
                continue
            other = self._registry.sourceLiveAt(source, self)
            if other is NOT_TRACKED or other is None:
                continue
            live = other if live is NOT_TRACKED or live is None else max(live, other)
        return live

    @staticmethod
    def _freshOf(obs: Observation, liveAt: Any) -> float:
        if liveAt is NOT_TRACKED or liveAt is None:
            return obs.at
        return max(obs.at, liveAt)

    @classmethod
    def _ageOf(cls, obs: Observation, now: float, liveAt: Any) -> float:
        # A live feed's liveAt can be a moment past now; age is never negative.
        return max(0.0, now - cls._freshOf(obs, liveAt))

    def freshAt(self, field: str) -> Optional[float]:
        # When the value was last known current: its stamp, or later when a
        # live feed vouches for it. Age and read cutoffs share this rule.
        obs = self.latest(field)
        if obs is None:
            return None
        return self._freshOf(obs, self._liveAt(field, obs))

    def age(self, field: str) -> Optional[float]:
        # now is read before liveness: a live feed's liveAt is "now", and a
        # later now would make its value a hair old and miss maxAge 0.
        now = self._clock()
        fresh = self.freshAt(field)
        if fresh is None:
            return None
        return max(0.0, now - fresh)

    def trusted(
        self, field: str, exclude: Collection[str] = ()
    ) -> Optional[Observation]:
        obs = self.latestFrom(field, exclude)
        if obs is None:
            # Never fall back to the latest: it may be excluded.
            return None
        liveAt = self._liveAt(field, obs, exclude)
        now = self._clock()
        write = self.lastWrite(field)
        # Strictly newer: an observation stamped at the instant of our own
        # write is not trusted over it.
        if write is None or obs.at > write.at:
            return obs
        # Healthy report-on-change feed that had time to report a change and
        # did not: our write did not land, so its value stands.
        if (
            liveAt is not NOT_TRACKED
            and liveAt is not None
            and now - write.at > FEED_LAG
        ):
            return obs
        return None

    # Sync state is a feed's own latest "state" observation and its age.

    def telemetryState(self) -> Tuple[Optional[Observation], Optional[float]]:
        # The newest telemetry reading
        others = set(self.reported("state")) - TELEMETRY_SOURCES
        obs = self.latestFrom("state", exclude=others)
        if obs is None:
            return self.latest("state"), None
        return obs, self._ageOf(obs, self._clock(), self._liveAt("state", obs))

    @property
    def syncSource(self) -> str:
        # The module keeping the car current, never shown: the TeslaAPI
        # module (either slot) when no telemetry feed is live
        obs, age = self.telemetryState()
        if age is not None and age <= self.SYNC_TIMEOUT:
            return obs.source
        return "TeslaAPI"

    def value(self, field: str, default: Any = None) -> Any:
        obs = self.latest(field)
        return default if obs is None else obs.value

    def noteWrite(self, field: str, value: Any, source: str) -> Observation:
        return self._store(self._writes, field, value, source, None)

    def read(
        self,
        field: str,
        maxAge: Optional[float],
        allowWake: bool = False,
        providers: Optional[Collection[Any]] = None,
        force: bool = False,
        since: Optional[float] = None,
        wait: Optional[bool] = None,
    ) -> Optional[Observation]:
        # providers (Provider objects or names) limits the provider order's
        # read cascade to those, in cost order. force skips the freshness
        # check: a live report-on-change feed keeps age() at 0, which a
        # restore must not trust. maxAge None still never fetches.
        # The cutoff is since (an event's time: a value stamped before it
        # cannot show the event), else now - maxAge. wait lets a provider
        # hold for a value stamped after the cutoff; it defaults on for an
        # event cutoff, where a fresh stamp is worth waiting for.
        now = self._clock()
        latest = self.latest(field)
        if maxAge is None or self._registry is None:
            return latest
        cutoff = since if since is not None else now - maxAge
        if wait is None:
            wait = since is not None
        if latest is not None and not force:
            fresh = self.freshAt(field)
            # A value not newer than our own write (inside the feed lag) is
            # not fresh: it may predate the write.
            if fresh is not None and fresh >= cutoff and self.trusted(field):
                return latest
        order = getattr(self._registry, "providerOrder", None)
        # No lock is held here: providers may do I/O.
        got = (
            order.read(self, field, allowWake, providers, cutoff, wait)
            if order
            else None
        )
        return got if got is not None else self.latest(field)

    # Claims

    def claim(
        self,
        provider: str,
        canCommand: Union[bool, Callable[[], bool]],
        status: str = "",
        keepsAlive: bool = True,
    ) -> Claim:
        c = Claim(provider, canCommand, status, self._clock(), keepsAlive)
        with self._lock:
            self._claims[provider] = c
        return c

    def dropClaim(self, provider: str) -> bool:
        with self._lock:
            return self._claims.pop(provider, None) is not None

    @property
    def claims(self) -> Dict[str, Claim]:
        with self._lock:
            return dict(self._claims)

    # Attachments

    def attach(self, name: str, obj: Any) -> None:
        with self._lock:
            self._attachments[name] = obj

    def attachment(self, name: str) -> Optional[Any]:
        with self._lock:
            return self._attachments.get(name)

    def attachmentNames(self) -> List[str]:
        with self._lock:
            return sorted(self._attachments)

    @property
    def name(self) -> str:
        obs = self.latest("name")
        return obs.value if obs is not None and obs.value else ""

    def appearance(self) -> dict:
        # The known appearance fields, keyed as compositor.js reads them
        return {
            key: self.value(field)
            for key, field in APPEARANCE.items()
            if self.value(field)
        }

    def summary(self) -> dict:
        # What the Vehicles pages and the debug dump read
        with self._lock:
            lastSeen, lastSeenSource = self.lastSeen, self.lastSeenSource
        return {
            "vin": self.vin,
            "name": self.name,
            "anonymous": self.isAnonymous,
            "point": self.key[5:] if self.isAnonymous else self.value("twcVin"),
            "lastSeenAge": self._clock() - lastSeen,
            "lastSeenSource": lastSeenSource,
            "appearance": self.appearance(),
        }
