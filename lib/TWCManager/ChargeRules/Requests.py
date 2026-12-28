"""
Per-car charge requests: the cars here a late rule must start now, and the
rate each started car is held at.

A car stays started (latched) until its window ends or it reaches its
target, so a moving estimate of its need never stops and restarts it.
Latches live in settings, which loadSettings replaces after the master is
built, so they are read afresh each pass.

House load comes and goes, so a start is also planned against the net load
the grid limit is held against (getNetLoadAmps) at the same time on each of
the last two days, kept in settings as a mean per 15-minute slot. The load,
not what a grid limit left, so the history holds when the limit changes.
"""

import datetime
import logging
import math
from typing import FrozenSet, NamedTuple, Optional

from TWCManager.ChargeRules import Planner
from TWCManager.ChargeRules.Rule import Rule, between, legacyRule, number, windows
from TWCManager.Vehicle import Presence
from TWCManager.Vehicle.Phases import carPhases
from TWCManager.Vehicle.Providers.Provider import vehicleMaxAmps
from TWCManager.Vehicle.Registry.Fields import READ_MAX_AGE

logger = logging.getLogger(__name__.split(".")[0] + ".ChargeRules")

CHARGE_EFFICIENCY = 0.9
REPLAN_SECS = 300
SELF_CAPPED = 0.9  # of its offer
KEY = "chargeRequests"
SLOT = 900
DAY = 86400 // SLOT


class PointFact(NamedTuple):
    maxWatts: float
    minWatts: float
    budgets: FrozenSet[str]
    offered: float  # its target as last distributed


class Hold(NamedTuple):
    watts: float
    limit: Optional[int]  # None: the car's own limit
    rule: str


class Latch(NamedTuple):
    rule: str
    end: datetime.datetime  # naive local, its window's end
    start: datetime.datetime  # when it latched: the car's planned start since


class _Car(NamedTuple):
    # A plugged-in car under a late rule; planned when its point is known
    rule: Rule
    row: dict  # its status
    reached: bool
    fact: Optional[PointFact]
    demand: Optional[Planner.Demand]


def _latch(entry):
    # A stored latch, or None
    try:
        rule = entry["rule"]
        end, start = map(
            datetime.datetime.fromisoformat, (entry["end"], entry["start"])
        )
        naive = end.tzinfo is None and start.tzinfo is None
        return Latch(rule, end, start) if isinstance(rule, str) and naive else None
    except (TypeError, KeyError, ValueError):
        return None


def _reportedNeed(car, target, fact, full):
    # The offered Wh a charging car's own time to its limit implies, when that
    # limit is the target: its time already allows for its taper. Its amps by
    # its volts are apparent watts, as the plan counts them
    age = car.age("timeToFullCharge")
    if age is None or age > READ_MAX_AGE or car.value("chargingState") != "Charging":
        return None
    if number(car.value("chargeLimit")) != target:
        return None
    fields = ("timeToFullCharge", "actualCurrent", "voltage")
    hours, amps, volts = (number(car.value(f), 0) for f in fields)
    watts = amps * volts * (carPhases(car) or 1)
    if hours <= 0 or watts <= 0:
        return None
    # A car drawing well under its offer is capping itself, so more would not
    # shorten its time. A tenth clears whole-amp rounding; a taper step is 12%.
    # A car on fewer phases than its point offers looks capped too: planned at
    # full rate, it starts early
    return hours * (full if watts < SELF_CAPPED * fact.offered else watts)


def _stored(latches):
    return {
        k: {"rule": x.rule, "end": x.end.isoformat(), "start": x.start.isoformat()}
        for k, x in latches.items()
    }


def _slots(store):
    # The recorded slots, as slot: mean amps. Stored compactly, as the first
    # slot's number and a mean or null for each slot from it
    raw = store.get("load") if isinstance(store, dict) else None
    try:
        first, amps = int(raw["from"]), raw["amps"]
    except (KeyError, TypeError, ValueError):
        return {}
    slots = {}
    for slot, x in enumerate(amps if isinstance(amps, list) else (), first):
        try:
            slots[slot] = float(x)
        except (TypeError, ValueError):
            pass
    return slots


class ChargeRequests:
    def __init__(self, master):
        self.master = master
        self.holds = {}
        self.changed = frozenset()
        self.blockedBy = None
        # Each held car's rate before its rule's cap is shared, and when set
        self._rated = {}
        self._status = []
        # The load slot in progress: its number, unrounded mean and readings
        self._running = (None, 0, 0)

    def rules(self):
        # A late car charges to the Scheduled Charging policy's limit, as
        # overridden; legacyRule keeps it only where enforcePolicy would apply it
        policy = self.master.getModuleByName("Policy")
        scheduled = policy.getPolicyByName("Scheduled Charging") if policy else None
        limit = policy.policyValue(scheduled.get("charge_limit")) if scheduled else None
        rule = legacyRule(self.master.settings, limit)
        return [rule] if rule else []

    def scheduledNow(self, now):
        """The every-car "start" rule whose window holds now."""
        starts = [r for r in self.rules() if r.timing == "start" and r.car is None]
        return next(
            (r for r in starts if any(w.start <= now for w in windows(r, now))), None
        )

    def _load(self):
        # The valid stored latches, and whether the store holds anything else
        with self.master.settingsLock:
            store = self.master.settings.get(KEY)
            raw = store.get("latches") if isinstance(store, dict) else None
            stored = raw if isinstance(raw, dict) else {}
            latches = {k: _latch(e) for k, e in stored.items()}
        latches = {k: x for k, x in latches.items() if x}
        dropped = sorted(stored.keys() - latches.keys())
        if dropped:
            logger.warning("Dropped malformed charge request latches: %s", dropped)
        return latches, bool(dropped) or (store is not None and stored is not raw)

    def _store(self, latches):
        with self.master.settingsLock:
            store = self.master.settings.get(KEY)
            store = store if isinstance(store, dict) else {}
            self.master.settings[KEY] = dict(store, latches=_stored(latches))
        self.master.queue_background_task({"cmd": "saveSettings"})

    def record(self, when):
        """Add the house's net load at epoch time when, once an EMS has
        reported. Every value 0 is no reading: an EMS that has never answered
        reports 0, and a metered house never draws nothing."""
        m = self.master
        if not any([*m.consumptionValues.values(), *m.generationValues.values()]):
            return
        amps = m.getNetLoadAmps()
        slot = int(when // SLOT)
        with m.settingsLock:
            store = m.settings.get(KEY)
            store = store if isinstance(store, dict) else {}
            # Dropping slots ahead of a clock set back bounds the list
            slots = {
                k: x for k, x in _slots(store).items() if slot - 2 * DAY <= k <= slot
            }
            new = slot not in slots
            running, mean, count = self._running
            if new:
                mean, count = 0, 0
            elif running != slot:  # restarted: the stored mean is one reading
                mean, count = slots[slot], 1
            mean += (amps - mean) / (count + 1)
            self._running = (slot, mean, count + 1)
            slots[slot] = round(mean, 1)
            first = min(slots)
            load = [slots.get(k) for k in range(first, slot + 1)]
            m.settings[KEY] = dict(store, load={"from": first, "amps": load})
        # Saved hourly; a deliberate shutdown saves settings, so only a
        # power loss can lose up to the hour in progress
        if new and slot % 4 == 0:
            m.queue_background_task({"cmd": "saveSettings"})

    def pastLoad(self, start, end):
        """The mean load over start to end (naive local) on the last two
        days, or None with no history then."""
        with self.master.settingsLock:
            slots = _slots(self.master.settings.get(KEY))
        means = []
        for slot in range(
            int(start.timestamp() // SLOT), int(end.timestamp() // SLOT) + 1
        ):
            seen = [slots[s] for s in (slot - DAY, slot - 2 * DAY) if s in slots]
            if seen:
                means.append(sum(seen) / len(seen))
        return sum(means) / len(means) if means else None

    def update(self, now, blockedBy):
        before, self.blockedBy = self.holds, blockedBy
        latches, stale = self._load()
        # An overriding policy holds no car, but a started car stays started
        holds, kept = ({}, latches) if blockedBy else self._plan(now, latches)
        if stale or kept != latches:
            self._store(kept)
        # changed first: a reader that sees the new holds sees their changes
        self.changed, self.holds = frozenset(before.keys() ^ holds.keys()), holds

    def drop(self):
        # Every car follows the site policy; latches are left as stored
        self.changed, self.holds = frozenset(self.holds), {}

    def _demands(self, now, rules, supply):
        # Each plugged-in car under each late rule, by (key, rule), with a
        # charging point or not
        master, found = self.master, {}
        # The setting stands in for a car whose pack is neither reported nor learned
        packKWh = number(master.getScheduledAmpsBatterySize()) or 100
        for rule in rules:
            spans = windows(rule, now) if rule.timing == "late" else []
            for car in master.vehicleRegistry.vehicles() if spans else ():
                # An unnamed car may be named mid-plan; its latch would not follow
                if car.vin is None or rule.car not in (None, car.vin):
                    continue
                if not Presence.pluggedHere(master, car):
                    continue
                # A limit we hold the car at is ours, not its own
                held = master.heldLimits.get(car.vin)
                own = held.outside if held else number(car.value("chargeLimit"))
                target = rule.limit or own or 100
                fact = master.pointFacts.get(car.key)
                row = {
                    "rule": rule.id,
                    "vin": car.vin,
                    "target": target,
                    "packKWh": car.pack() or packKWh,
                    "deadline": spans[0].end,
                    "plannedStart": None,
                    "started": False,
                    "blockedBy": None if fact else "no charging point",
                }
                soc = number(car.value("batteryLevel"))
                reached = soc is not None and soc >= target
                demand = None
                if fact is not None:
                    # Planned in the watts offered, as the budgets count them:
                    # each delivers the power factor's share at the car
                    amps = master.convertWattsToAmps(fact.maxWatts)
                    factor = master.getRealPowerFactor(amps)
                    # Wh offered per point of charge
                    perPoint = row["packKWh"] * 10 / CHARGE_EFFICIENCY / factor
                    # The car's own maximum where known, else the point's
                    carAmps = vehicleMaxAmps(car, {"wiringMaxAmpsPerTWC": amps})
                    carWatts = master.convertAmpsToWatts(carAmps)
                    # It charges no faster than the slower of it and its point
                    full = min(fact.maxWatts, carWatts)
                    estimate = Planner.owedWattHours(
                        soc or 0, target, perPoint, full, carWatts
                    )
                    wattHours = _reportedNeed(car, target, fact, full) or estimate
                    budgets = fact.budgets | {"site", "rule:" + rule.id} & supply.keys()
                    demand = Planner.Demand(
                        car.key,
                        rule.id,
                        *spans[0],
                        wattHours,
                        full,
                        frozenset(budgets),
                    )
                found[(car.key, rule.id)] = _Car(rule, row, reached, fact, demand)
        return found

    def _plan(self, now, latches):
        # The latches kept or begun this pass, and the holds they make
        master, rules = self.master, self.rules()
        supply = {k: w for k, w in master._budgets().items() if w != math.inf}
        grid = master.gridAllowanceAmps  # the wiring's where no grid limit is set
        wiring = master.config["config"]["wiringMaxAmpsAllTWCs"]
        site = wiring if grid is None else min(wiring, grid)
        supply["site"] = master.convertAmpsToWatts(site)
        for rule in rules:
            if rule.amps:
                supply["rule:" + rule.id] = master.convertAmpsToWatts(rule.amps)
        found = self._demands(now, rules, supply)
        demands = [car.demand for car in found.values() if car.demand]
        # What the limit leaves over the house's usual draw until the last
        # deadline. Not the reading now: a latch lasts, so one reading in a
        # spike of house load would start a car hours early. The live
        # allowance still caps the rate it is held at
        limit = master.config["config"].get("maxAmpsAllowedFromGrid")
        last = max((d.deadline for d in demands), default=None)
        load = self.pastLoad(now, last) if limit and last else None
        if load is not None:
            room = master.getGridRoom(limit, load)
            supply["site"] = master.convertAmpsToWatts(min(wiring, room))
        waits = Planner.slack(demands, supply, now)
        # A latch lasts while its rule is late and the window it ends with
        # has opened, in real time across a clock change
        late = [r for r in rules if r.timing == "late"]
        opened = lambda w: between(w.start, now) >= datetime.timedelta()
        ends = {r.id: {w.end for w in windows(r, now) if opened(w)} for r in late}
        kept = {}
        for key, latch in latches.items():
            car = found.get((key, latch.rule))
            if latch.end in ends.get(latch.rule, ()) and not (car and car.reached):
                kept[key] = latch
        rated = {}
        for (key, ruleId), car in found.items():
            # A car at its target owes nothing, so has no wait
            wait = waits.get((key, ruleId))
            if wait is not None and key not in kept and wait <= datetime.timedelta():
                kept[key] = Latch(ruleId, car.demand.deadline, now)
            latch = kept.get(key)
            car.row["started"] = started = latch is not None and latch.rule == ruleId
            if not started:
                if wait is not None:
                    # The wait is real time, the start a local clock time
                    start = now.astimezone() + max(wait, datetime.timedelta())
                    car.row["plannedStart"] = start.astimezone().replace(tzinfo=None)
                continue
            car.row["plannedStart"] = latch.start
            cap = supply.get("rule:" + ruleId, math.inf)
            # Until its point is known, as after a restart, a car is held
            # at no rate of its own
            watts, at = (key in self.holds and self._rated.get(key)) or (0, None)
            age = between(at, now).total_seconds() if at else math.inf
            if car.demand and age >= REPLAN_SECS:
                hours = between(now, latch.end).total_seconds() / 3600
                full = min(car.demand.fullWatts, cap)
                watts = Planner.heldWatts(
                    car.demand.wattHours, hours, full, car.fact.minWatts
                )
                at = now
            rated[key] = (watts, at, car.rule, cap)
        self._rated = {k: x[:2] for k, x in rated.items() if x[1]}
        # A rule's amps cap the total its cars are held at
        total = {}
        for watts, _, rule, _ in rated.values():
            total[rule.id] = total.get(rule.id, 0) + watts
        holds = {
            key: Hold(w * min(1, cap / max(total[r.id], 1)), r.limit, r.id)
            for key, (w, _, r, cap) in rated.items()
        }
        self._status = [car.row for car in found.values()]
        return holds, kept

    def heldWatts(self):
        return sum(h.watts for h in self.holds.values())

    def limitFor(self, vehicle, policyLimit):
        """The hold's limit for a held car (None releases), else policyLimit."""
        hold = self.holds.get(vehicle.key)
        return policyLimit if hold is None else hold.limit

    def status(self):
        """Per rule and car: rule, vin, target, packKWh, deadline, plannedStart,
        started, blockedBy (a car's own, else the overriding policy)."""
        return [
            dict(x, blockedBy=x["blockedBy"] or self.blockedBy) for x in self._status
        ]
