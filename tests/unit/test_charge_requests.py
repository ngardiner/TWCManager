"""ChargeRequests: which plugged-in cars a late rule has started, and the
rate each started car is held at."""

import json
import os
import threading
import time
from datetime import datetime, timedelta

import pytest

from TWCManager.ChargeRules.Requests import ChargeRequests, PointFact
from TWCManager.ChargeRules.Rule import Rule
from TWCManager.Policy.Policy import Policy
from TWCManager.TWCMaster import TWCMaster
from TWCManager.Vehicle import Presence
from TWCManager.Vehicle.Reconcile.HeldLimits import HeldLimits
from TWCManager.Vehicle.Registry.VehicleRegistry import VehicleRegistry

V = 240
VIN = "5YJ3E1EA1KF000001"
VIN2 = "5YJ3E1EA1KF000002"
# Monday noon; the late rule runs 20:00 to 07:00 every day
MON = datetime(2026, 12, 21, 12, 0)
TUE_7 = datetime(2026, 12, 22, 7, 0)
# 92% -> 99% in points of full-rate time: the rate falls 12% a point, so
# the seven take 13.0. The last point is an hour at the point's full rate
TAPER = sum(1 / (1 - 0.12 * k) for k in range(7))
HOUR = 32 * V
LATE = {
    "scheduledAmpsMax": 32,
    "scheduledAmpsStartHour": 20,
    "scheduledAmpsEndHour": 7,
    "scheduledAmpsDaysBitmap": 0x7F,
    "scheduledAmpsFlexStart": 1,
    "scheduledAmpsBatterySize": 100,
}


def _master(monkeypatch, settings=LATE, limit=0):
    m = TWCMaster.__new__(TWCMaster)
    m.config = {
        "config": {
            "defaultVoltage": V,
            "numberOfPhases": 1,
            "wiringMaxAmpsAllTWCs": 40,
            "minAmpsPerTWC": 6,
            "scheduledLimit": limit,
        }
    }
    m.vehicleRegistry = VehicleRegistry(m.config)
    m.settings = dict(settings)
    m.settingsLock = threading.RLock()
    m.heldLimits = HeldLimits(m)
    m.queued = []
    m.queue_background_task = m.queued.append
    # The default policies: Scheduled Charging's limit is scheduledLimit
    policy = Policy(m)
    m.getModuleByName = lambda n: policy if n == "Policy" else None
    m.getVoltageMeasurement = lambda: (V, 1)
    # Each car on a 32 A point on the Gen2 wiring
    point = PointFact(32 * V, 6 * V, frozenset({"Gen2TWCs"}), 32 * V)
    m.pointFacts = {VIN: point, VIN2: point}
    monkeypatch.setattr(Presence, "pluggedHere", lambda m, v: True)
    return m


def _car(m, level=None, vin=VIN):
    car = m.vehicleRegistry.getOrCreate(vin, "t")
    if level is not None:
        car.observe("batteryLevel", level, "t")
    return car


def _at(hour, minute=0, second=0):
    # That time in the night from Monday into Tuesday
    day = MON.date() + timedelta(days=hour < 12)
    return datetime(day.year, day.month, day.day, hour, minute, second)


def test_a_car_latches_when_its_slack_runs_out_and_stays_latched_when_the_estimate_moves(
    monkeypatch,
):
    # 50% -> 100% of 100 kWh at 7.68 kW, less 10% lost, with the taper and
    # the last hour: 8.96 h, plus the margin, so the car must start by 21:47
    m = _master(monkeypatch)
    car = _car(m, 50)
    requests = ChargeRequests(m)
    requests.update(_at(21, 30), None)
    assert requests.holds == {} and requests.changed == frozenset()
    requests.update(_at(22, 0), None)
    assert set(requests.holds) == {VIN} and requests.changed == {VIN}
    # A higher reading leaves 4 h of slack: a planner without the latch
    # would stop the car now and start it again later
    car.observe("batteryLevel", 80, "t")
    requests.update(_at(22, 5), None)
    assert set(requests.holds) == {VIN} and requests.changed == frozenset()
    assert requests.status()[0]["plannedStart"] == _at(22, 0)


def test_a_limit_we_hold_the_car_at_is_not_its_target(monkeypatch):
    # A policy holds the car at 50 and it reports 50; its own limit is 90.
    # Taken for its target, the car at 60% would look done and never start
    m = _master(monkeypatch, dict(LATE, chargeLimits={VIN: [90, 50]}))
    car = _car(m, 60)
    car.observe("chargeLimit", 50, "t")
    requests = ChargeRequests(m)
    requests.update(_at(6), None)
    assert set(requests.holds) == {VIN}


def test_a_car_at_its_target_is_released_and_never_starts_again(monkeypatch):
    m = _master(monkeypatch, limit=80)
    car = _car(m, 50)
    requests = ChargeRequests(m)
    requests.update(_at(3, 0), None)
    assert set(requests.holds) == {VIN}
    car.observe("batteryLevel", 80, "t")
    for minutes in range(0, 4 * 60, 30):
        requests.update(_at(3, 1) + timedelta(minutes=minutes), None)
        assert requests.holds == {}


def test_unknown_state_of_charge_is_planned_as_empty_not_for_the_whole_window(
    monkeypatch,
):
    # No earlier bound, so the window opens 48 h before 07:00. Empty to 80%
    # of 100 kWh at 7.68 kW is 11.57 h, plus the margin: start by 19:11
    m = _master(monkeypatch)
    _car(m)
    requests = ChargeRequests(m)
    rule = Rule("r", "late", None, 7 * 60, days=0x7F, limit=80)
    requests.rules = lambda: [rule]
    for at, held in [
        (TUE_7 - timedelta(hours=47), False),
        (_at(19, 5), False),
        (_at(19, 15), True),
    ]:
        requests.update(at, None)
        assert bool(requests.holds) is held, at


def test_a_latch_survives_restart(monkeypatch):
    m = _master(monkeypatch)
    car = _car(m, 50)
    ChargeRequests(m).update(_at(23, 45), None)
    # Restart: the master is built before its settings are loaded, its
    # points are known only once the distributor has run, and the car's
    # new reading would not start it yet
    saved = json.loads(json.dumps(m.settings))
    m.settings = dict(LATE)
    requests = ChargeRequests(m)
    m.settings, facts, m.pointFacts = saved, m.pointFacts, {}
    car.observe("batteryLevel", 90, "t")
    requests.update(_at(23, 50), None)
    assert set(requests.holds) == {VIN}
    # Rated as soon as its point is known, at the floor of half its rate
    m.pointFacts = facts
    requests.update(_at(23, 51), None)
    assert requests.holds[VIN].watts == 16 * V


def test_an_overriding_policy_drops_holds_and_keeps_latches(monkeypatch):
    m = _master(monkeypatch)
    car = _car(m, 50)
    requests = ChargeRequests(m)
    requests.update(_at(23, 45), None)
    requests.update(_at(23, 46), "Grid Offline")
    assert requests.holds == {} and requests.changed == {VIN}
    assert requests.blockedBy == "Grid Offline"
    car.observe("batteryLevel", 80, "t")
    requests.update(_at(23, 50), None)
    assert set(requests.holds) == {VIN} and requests.blockedBy is None


def test_the_held_rate_is_not_rerated_inside_five_minutes(monkeypatch):
    # Latched at the point's full rate; at 90% it owes 2 points, the taper
    # and the last hour; the points in real watts, so more watts offered at a
    # 0.9 factor
    m = _master(monkeypatch)
    m.config["config"].update(realPowerFactorMinAmps=0.9, realPowerFactorMaxAmps=0.9)
    car = _car(m, 50)
    requests = ChargeRequests(m)
    requests.update(_at(3, 0), None)
    assert requests.holds[VIN].watts == pytest.approx(32 * V)
    car.observe("batteryLevel", 90, "t")
    requests.update(_at(3, 0, 30), None)
    assert requests.holds[VIN].watts == pytest.approx(32 * V)
    requests.update(_at(3, 5), None)
    expected = ((2 + TAPER) * 1e3 / 0.9 / 0.9 + HOUR) / (235 / 60)
    assert requests.holds[VIN].watts == pytest.approx(expected)


def test_a_shared_budget_is_planned_in_the_watts_it_offers(monkeypatch):
    # 20 A of wiring, below the point's 32 A, at a 0.9 factor: 7 points and
    # the taper of 100 kWh, less 10% lost, take 22.2 kWh real, so 24.7 kWh
    # offered, and the last hour at the point's full rate
    m = _master(monkeypatch)
    m.config["config"].update(
        wiringMaxAmpsAllTWCs=20, realPowerFactorMinAmps=0.9, realPowerFactorMaxAmps=0.9
    )
    _car(m, 85)
    requests = ChargeRequests(m)
    requests.update(_at(23, 0), None)
    need = timedelta(hours=((7 + TAPER) * 1000 / 0.9 / 0.9 + HOUR) / (20 * V))
    start = requests.status()[0]["plannedStart"]
    assert abs(start - (TUE_7 - timedelta(minutes=15) - need)) < timedelta(seconds=1)


@pytest.mark.parametrize(
    "change, at",
    [
        # A deadline moved earlier ends the latch at the new one
        ({"scheduledAmpsEndHour": 5}, _at(5, 30)),
        # A start moved later than now: the car waits for it
        ({"scheduledAmpsStartHour": 1}, _at(0, 30)),
        # A start rule leaves the car to the site policy
        ({"scheduledAmpsFlexStart": 0}, _at(23, 50)),
    ],
)
def test_a_latch_ends_when_its_window_no_longer_holds_now(monkeypatch, change, at):
    m = _master(monkeypatch)
    _car(m, 20)
    requests = ChargeRequests(m)
    requests.update(_at(23, 45), None)
    m.settings.update(change)
    requests.update(at, None)
    assert requests.holds == {}
    assert m.settings["chargeRequests"] == {"latches": {}}


@pytest.fixture
def new_york():
    # US clocks skip from 02:00 to 03:00 on Sunday 2026-03-08
    old = os.environ.get("TZ")
    os.environ["TZ"] = "America/New_York"
    time.tzset()
    yield
    if old is None:
        del os.environ["TZ"]
    else:
        os.environ["TZ"] = old
    time.tzset()


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="needs time.tzset")
def test_a_spring_forward_night_is_planned_in_real_hours(monkeypatch, new_york):
    # 60% -> 100% of 100 kWh, less 10% lost, at 7.68 kW is 7.51 h with the
    # taper and the last hour, plus the margin: 07:00 is an hour nearer
    # than the clock says, so start by 22:14
    m = _master(monkeypatch)
    _car(m, 60)
    requests = ChargeRequests(m)
    requests.update(datetime(2026, 3, 7, 22, 10), None)
    assert requests.holds == {}
    requests.update(datetime(2026, 3, 7, 22, 20), None)
    # Rated for the 7 h 40 m truly left
    expected = ((32 + TAPER) * 1e3 / 0.9 + HOUR) / (7 + 40 / 60)
    assert requests.holds[VIN].watts == pytest.approx(expected)


@pytest.mark.parametrize(
    "stored",
    [
        {"latches": {"x": "oops", "y": {"rule": 3}}},
        {"latches": {VIN: {"rule": "legacy", "end": "tomorrow", "start": "now"}}},
        {
            "latches": {
                VIN: {
                    "rule": "legacy",
                    "end": "2026-12-22T07:00:00+00:00",
                    "start": "2026-12-21T23:45:00+00:00",
                }
            }
        },
        {"latches": []},
        "oops",
    ],
)
def test_garbage_in_stored_latches_is_dropped(monkeypatch, stored):
    m = _master(monkeypatch, dict(LATE, chargeRequests=stored))
    _car(m, 50)
    requests = ChargeRequests(m)
    requests.update(_at(21), None)
    assert requests.holds == {}
    assert m.settings["chargeRequests"] == {"latches": {}}


@pytest.mark.parametrize(
    "amps, levels, at, watts",
    [
        # 10 kWh / 0.9 over the 4 h left, under the rule's 12 A, above half
        # of it but below half the point's 32 A
        (12, [80], _at(3), [10e3 / 0.9 / 4]),
        # Two cars that each need more than the rule's 20 A share it
        (20, [50, 50], _at(20), [10 * V, 10 * V]),
    ],
)
def test_a_rules_amps_cap_what_its_cars_are_held_at(
    monkeypatch, amps, levels, at, watts
):
    # To 90%, short of the taper
    m = _master(monkeypatch, dict(LATE, scheduledAmpsMax=amps), limit=90)
    for vin, level in zip((VIN, VIN2), levels):
        _car(m, level, vin)
    requests = ChargeRequests(m)
    requests.update(at, None)
    assert [h.watts for h in requests.holds.values()] == pytest.approx(watts)


@pytest.mark.parametrize(
    "readings, pack",
    [
        # 15 kWh over a 21-point rise, a point of which may be rounding
        ([(40, 0), (51, 7.5), (61, 15)], 75),
        # Nine points prove too little
        ([(40, 0), (49, 6.75)], None),
        # The last session's 5 kWh, then the counter's reset: not 50 kWh
        ([(40, 5), (40, 0), (61, 15)], 75),
        # 30 kWh over 10 points is no pack
        ([(40, 0), (50, 30)], None),
        # A second session moves the first's 75 a quarter of the way to its
        # own 85, however many readings it takes
        ([(40, 0), (61, 15), (61, 0), (72, 8.5), (82, 17)], 77.5),
        # A level that rises once charging has stopped added nothing
        ([(40, 0), (51, 7.5), (52, 7.5)], 75),
        # Drained while plugged in, then charged again: the drained points'
        # charge is in the counter but not in the rise from 40
        ([(40, 0), (80, 29.25), (70, 29.25), (81, 36.75)], 75),
        # An unseen charge away after the unplug is not this session's
        ([(20, 0), (31, 7.5), "unplug", (58, 26.25)], 75),
    ],
)
def test_a_cars_pack_is_learned_from_its_charging(monkeypatch, readings, pack):
    m = _master(monkeypatch)
    m.vehicleRegistry.onObserve = lambda *a: Presence.noteObservation(m, *a)
    car = _car(m)
    for at, reading in enumerate(readings):
        if reading == "unplug":
            car.mark("unplug", at)
            continue
        car.observe("batteryLevel", reading[0], "t", at=at)
        car.observe("chargeEnergyAdded", reading[1], "t", at=at)
    assert car.packKWh == (pack and pytest.approx(pack))


@pytest.mark.parametrize(
    "reported, pack",
    [
        (None, 50),
        # The pack the car reports wins over the one learned
        (60, 60),
        # A reported pack no car has is not believed
        (500, 50),
    ],
)
def test_a_car_is_planned_from_its_reported_or_learned_pack(
    monkeypatch, reported, pack
):
    # 50% -> 100% of a learned 50 kWh, less 10% lost, at 7.68 kW, with the
    # taper and the last hour: 4.98 h, plus the margin, so start by 01:46,
    # not the setting's 21:47
    learned = VehicleRegistry({})
    car = learned.getOrCreate(VIN, "t")
    for energy, level in [(0, 40), (25, 91)]:
        car.notePack(energy, level, Presence.NEVER)
    m = _master(monkeypatch)
    m.vehicleRegistry.load(learned.toJSON())
    car = _car(m, 50)
    if reported:
        car.observe("nominalPackKWh", reported, "FleetTelemetryMQTT")
    requests = ChargeRequests(m)
    requests.update(_at(23, 0), None)
    need = timedelta(hours=(pack * 10 * (42 + TAPER) / 0.9 + HOUR) / (32 * V))
    start = requests.status()[0]["plannedStart"]
    assert abs(start - (TUE_7 - timedelta(minutes=15) - need)) < timedelta(seconds=1)


@pytest.mark.parametrize(
    "state, limit, age, offered, most, hours",
    [
        # 2 h at the 16 A it draws of 16 A offered: 7.68 kWh, 1 h at the
        # point's 32 A
        ("Charging", 80, 0, 16, None, 1),
        # Drawing 16 A of 32 A offered, it is capping itself: more would not
        # shorten its 2 h
        ("Charging", 80, 0, 32, None, 2),
        # The same, from a car whose own maximum is 16 A: still 2 h
        ("Charging", 80, 0, 32, 16, 2),
        # Otherwise 30% of 100 kWh, less 10% lost, at 7.68 kW: 4.34 h. The
        # car's time is to its own 90, not the rule's 80
        ("Charging", 90, 0, 16, None, 4.3403),
        # A car not charging has no time of its own to give
        ("Stopped", 80, 0, 16, None, 4.3403),
        # Nor is a time read ten minutes ago still the car's
        ("Charging", 80, 600, 16, None, 4.3403),
    ],
)
def test_a_charging_car_is_planned_from_its_own_time_to_full(
    monkeypatch, state, limit, age, offered, most, hours
):
    m = _master(monkeypatch, limit=80)
    m.pointFacts[VIN] = m.pointFacts[VIN]._replace(offered=offered * V)
    car = _car(m, 50)
    at = time.time() - age
    for field, value in [
        ("chargingState", state),
        ("chargeLimit", limit),
        ("timeToFullCharge", 2.0),
        ("actualCurrent", 16),
        ("voltage", V),
        ("phases", 1),
    ]:
        car.observe(field, value, "t", at=at)
    if most:
        car.observe("availableCurrent", offered, "t", at=at)
        car.observe("chargeCurrentRequestMax", most, "t", at=at)
    requests = ChargeRequests(m)
    requests.update(_at(23, 0), None)
    need = timedelta(hours=hours)
    start = requests.status()[0]["plannedStart"]
    assert abs(start - (TUE_7 - timedelta(minutes=15) - need)) < timedelta(seconds=1)


def test_a_car_slower_than_its_point_is_planned_and_held_at_its_own_rate(
    monkeypatch,
):
    # A 16 A car on the 32 A point. 70% -> 90% of 100 kWh, less 10% lost, at
    # 3.84 kW is 5.79 h, plus the margin: start by 00:57, not the 03:51 the
    # point's rate allows, and be held at no more than its 16 A
    m = _master(monkeypatch, limit=90)
    car = _car(m, 70)
    car.observe("availableCurrent", 32, "t", at=1)
    car.observe("chargeCurrentRequestMax", 16, "t", at=1)
    requests = ChargeRequests(m)
    requests.update(_at(23, 0), None)
    need = timedelta(hours=20 * 1000 / 0.9 / (16 * V))
    start = requests.status()[0]["plannedStart"]
    assert abs(start - (TUE_7 - timedelta(minutes=15) - need)) < timedelta(seconds=1)
    # Started; a lower reading owes more than it can draw in the time left
    requests.update(_at(1, 0), None)
    car.observe("batteryLevel", 50, "t")
    requests.update(_at(1, 10), None)
    assert requests.holds[VIN].watts == 16 * V


@pytest.mark.parametrize(
    "limit, target",
    [
        ("settings.cap", 60),
        # Outside 50 to 100 the policy sets no limit: the car keeps its own
        (-1, 85),
    ],
)
def test_an_overridden_scheduled_charging_limit_is_the_target(
    monkeypatch, limit, target
):
    m = _master(monkeypatch, limit=90)
    m.config["policy"] = {
        "override": [{"name": "Scheduled Charging", "charge_limit": limit}]
    }
    m.settings["cap"] = "60"
    policy = Policy(m)
    m.getModuleByName = lambda name: policy if name == "Policy" else None
    _car(m, 50).observe("chargeLimit", 85, "t")
    requests = ChargeRequests(m)
    requests.update(_at(21), None)
    assert requests.status()[0]["target"] == target


PILOT, MOST = "availableCurrent", "chargeCurrentRequestMax"


@pytest.mark.parametrize(
    "reports, amps",
    [
        # Seen once at 16 A under a 32 A pilot, then waiting on the idle
        # pilot, where it reports the pilot's 6 A
        ([(1, PILOT, 32), (1, MOST, 16), (2, PILOT, 6), (2, MOST, 6)], 16),
        # The Tesla API's order: a dropped offer's 6 A request comes before
        # its pilot, while the 32 A pilot is the last read's. Nothing learned
        ([(1, MOST, 32), (1, PILOT, 32), (2, MOST, 6), (2, PILOT, 6)], 32),
        # A higher maximum replaces a lower one, and a lower never replaces it
        ([(1, PILOT, 20), (1, MOST, 12), (2, PILOT, 32), (2, MOST, 16)], 16),
        ([(1, PILOT, 32), (1, MOST, 16), (2, PILOT, 20), (2, MOST, 12)], 16),
    ],
)
def test_a_cars_own_maximum_once_seen_plans_it_while_it_waits(
    monkeypatch, reports, amps
):
    # After a restart, 70% -> 90% of 100 kWh, less 10% lost, at the amps
    # learned, else the point's 32 A, plus the margin
    m = _master(monkeypatch)
    m.vehicleRegistry.onObserve = lambda *a: Presence.noteObservation(m, *a)
    car = _car(m)
    for at, field, value in reports:
        car.observe(field, value, "t", at=at)
    assert ({"cmd": "saveSettings"} in m.queued) is (amps != 32)
    saved = json.loads(json.dumps(m.vehicleRegistry.toJSON()))
    m = _master(monkeypatch, limit=90)
    m.vehicleRegistry.load(saved)
    _car(m, 70)
    requests = ChargeRequests(m)
    requests.update(_at(23, 0), None)
    need = timedelta(hours=20 * 1000 / 0.9 / (amps * V))
    start = requests.status()[0]["plannedStart"]
    assert abs(start - (TUE_7 - timedelta(minutes=15) - need)) < timedelta(seconds=1)


def _record(requests, at, amps, solar=0):
    # The house drawing amps more than the solar it makes, at naive local at
    requests.master.consumptionValues = {"ems": (amps + solar) * V}
    requests.master.generationValues = {"ems": solar * V}
    requests.record(at.timestamp())


def test_the_past_load_is_the_same_time_on_the_last_two_days(monkeypatch):
    # Stored junk, one value where yesterday's 23:30 would be
    day, slot = timedelta(days=1), timedelta(minutes=15)
    first = int((_at(23, 30) - day).timestamp() // 900)
    junk = {"from": first, "amps": ["junk"]}
    m = _master(monkeypatch, dict(LATE, chargeRequests={"load": junk}))
    requests = ChargeRequests(m)
    # Three days back is past the history kept once yesterday is recorded;
    # no EMS reading yet is not a load of 0
    _record(requests, _at(23) - 3 * day, 30)
    _record(requests, _at(23) - 2 * day, 20)
    _record(requests, _at(23) - 2 * day, 0)
    for at, amps in [(_at(23) - day, 10), (_at(23) - day, 14), (_at(23, 15) - day, 8)]:
        _record(requests, at, amps)
    # Solar beyond the house's draw is a negative load
    _record(requests, _at(23, 45) - day, -4, solar=6)
    # Restart: the history comes back from the saved settings
    m.settings = json.loads(json.dumps(m.settings))
    requests = ChargeRequests(m)
    for start, end, load in [
        # 23:00 averages yesterday's 12 and the day before's 20; 23:15 has
        # only yesterday's 8
        (_at(23), _at(23), 16),
        (_at(23), _at(23, 15) + slot / 2, 12),
        (_at(23, 30), _at(23, 30), None),
        (_at(23, 45), _at(23, 45), -4),
        (_at(23) - day, _at(23) - day, 20),
    ]:
        assert requests.pastLoad(start, end) == load, start


def test_a_slots_mean_keeps_small_changes_and_survives_a_restart(monkeypatch):
    junk = {"from": 0, "amps": 5}
    m = _master(monkeypatch, dict(LATE, chargeRequests={"load": junk}))
    requests = ChargeRequests(m)
    # Ten readings averaging 10.9, then one more after a restart, which
    # counts the stored mean as one reading
    for amps in [10] + [11] * 9:
        _record(requests, _at(23), amps)
    tomorrow = _at(23) + timedelta(days=1)
    assert requests.pastLoad(tomorrow, tomorrow) == 10.9
    m.settings = json.loads(json.dumps(m.settings))
    requests = ChargeRequests(m)
    _record(requests, _at(23, 5), 14.9)
    assert requests.pastLoad(tomorrow, tomorrow) == 12.9


@pytest.mark.parametrize(
    "config, history, amps",
    [
        # With no history, the 20 A the grid allows now
        ({"maxAmpsAllowedFromGrid": 30}, None, 20),
        # A house that drew 20 A the last two nights leaves 10 A of 30,
        # offered as the live allowance offers it at a 0.9 power factor
        (
            {
                "maxAmpsAllowedFromGrid": 30,
                "realPowerFactorMinAmps": 0.9,
                "realPowerFactorMaxAmps": 0.9,
            },
            20,
            10 / 0.9,
        ),
        # Leaving more than now: the 25 A history leaves of 30. One reading
        # taken in a spike of house load once started a car 30 hours early
        ({"maxAmpsAllowedFromGrid": 30}, 5, 25),
        # With no grid limit, history is not a cap
        ({"maxAmpsAllowedFromGrid": None}, 20, 20),
        # The limit raised from the 30 A the history was recorded under:
        # 15 A of 40, not the 5 A the old limit left
        ({"maxAmpsAllowedFromGrid": 40}, 25, 15),
    ],
)
def test_a_late_start_is_planned_against_the_load_of_the_last_two_nights(
    monkeypatch, config, history, amps
):
    # Below the taper, so the need is plain energy over the rate
    m = _master(monkeypatch, limit=90)
    m.config["config"]["maxAmpsAllowedFromGrid"] = 30
    requests = ChargeRequests(m)
    for back in range(0, 48 * 4) if history is not None else ():
        _record(requests, _at(23) - timedelta(minutes=15 * back), history)
    m.config["config"].update(config)
    m.gridAllowanceAmps = 20
    _car(m, 80)
    requests.update(_at(23), None)
    # 10% of 100 kWh, less 10% lost, at that rate in the watts offered,
    # plus the margin
    pf = config.get("realPowerFactorMaxAmps", 1)
    need = timedelta(minutes=15, hours=10 / 0.9 / pf / (amps * V / 1000))
    planned = requests.status()[0]["plannedStart"]
    assert abs(planned - (TUE_7 - need)) < timedelta(seconds=1)
