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
    m.getModuleByName = lambda n: None
    m.getVoltageMeasurement = lambda: (V, 1)
    # Each car on a 32 A point on the Gen2 wiring
    point = PointFact(32 * V, 6 * V, frozenset({"Gen2TWCs"}))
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
    # 50% -> 100% of 100 kWh at 7.68 kW, less 10% lost: 7.2 h, plus the
    # margin, so the car must start by 23:31
    m = _master(monkeypatch)
    car = _car(m, 50)
    requests = ChargeRequests(m)
    requests.update(_at(23, 0), None)
    assert requests.holds == {} and requests.changed == frozenset()
    requests.update(_at(23, 45), None)
    assert set(requests.holds) == {VIN} and requests.changed == {VIN}
    # A higher reading leaves 4 h of slack: a planner without the latch
    # would stop the car now and start it again later
    car.observe("batteryLevel", 80, "t")
    requests.update(_at(23, 50), None)
    assert set(requests.holds) == {VIN} and requests.changed == frozenset()
    assert requests.status()[0]["plannedStart"] == _at(23, 45)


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
    car.observe("batteryLevel", 80, "t")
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
    # Latched at the point's full rate; at 80% it needs 20 kWh / 0.9 over
    # the time left, in real watts, so more watts offered at a 0.9 factor
    m = _master(monkeypatch)
    m.config["config"].update(realPowerFactorMinAmps=0.9, realPowerFactorMaxAmps=0.9)
    car = _car(m, 50)
    requests = ChargeRequests(m)
    requests.update(_at(3, 0), None)
    assert requests.holds[VIN].watts == pytest.approx(32 * V)
    car.observe("batteryLevel", 80, "t")
    requests.update(_at(3, 0, 30), None)
    assert requests.holds[VIN].watts == pytest.approx(32 * V)
    requests.update(_at(3, 5), None)
    expected = 20e3 / 0.9 / (235 / 60) / 0.9
    assert requests.holds[VIN].watts == pytest.approx(expected)


def test_a_shared_budget_is_planned_in_the_watts_it_offers(monkeypatch):
    # 20 A of wiring, below the point's 32 A, at a 0.9 factor: 20% of
    # 100 kWh, less 10% lost, takes 22.2 kWh real, so 24.7 kWh offered
    m = _master(monkeypatch)
    m.config["config"].update(
        wiringMaxAmpsAllTWCs=20, realPowerFactorMinAmps=0.9, realPowerFactorMaxAmps=0.9
    )
    _car(m, 80)
    requests = ChargeRequests(m)
    requests.update(_at(23, 0), None)
    need = timedelta(hours=20 * 1000 / 0.9 / 0.9 / (20 * V))
    start = requests.status()[0]["plannedStart"]
    assert abs(start - (TUE_7 - timedelta(minutes=15) - need)) < timedelta(seconds=1)


def test_a_deadline_moved_earlier_ends_the_latch_at_the_new_one(monkeypatch):
    m = _master(monkeypatch)
    _car(m, 20)
    requests = ChargeRequests(m)
    requests.update(_at(23, 45), None)
    m.settings["scheduledAmpsEndHour"] = 5
    requests.update(_at(5, 30), None)
    assert requests.holds == {}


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
    # 40% of 100 kWh, less 10% lost, at 7.68 kW is 5.79 h, plus the margin:
    # 07:00 is an hour nearer than the clock says, so start by 23:57
    m = _master(monkeypatch)
    _car(m, 60)
    requests = ChargeRequests(m)
    requests.update(datetime(2026, 3, 7, 23, 50), None)
    assert requests.holds == {}
    requests.update(datetime(2026, 3, 7, 23, 59), None)
    # Rated for the 6 h 1 m truly left
    assert requests.holds[VIN].watts == pytest.approx(40e3 / 0.9 / (6 + 1 / 60))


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
        (12, [90], _at(3), [10e3 / 0.9 / 4]),
        # Two cars that each need more than the rule's 20 A share it
        (20, [50, 50], _at(20), [10 * V, 10 * V]),
    ],
)
def test_a_rules_amps_cap_what_its_cars_are_held_at(
    monkeypatch, amps, levels, at, watts
):
    m = _master(monkeypatch, dict(LATE, scheduledAmpsMax=amps))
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
    # 50% -> 100% of a learned 50 kWh, less 10% lost, at 7.68 kW: 3.62 h,
    # plus the margin, so start by 03:08, not the setting's 23:31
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
    need = timedelta(hours=pack * 500 / 0.9 / (32 * V))
    start = requests.status()[0]["plannedStart"]
    assert abs(start - (TUE_7 - timedelta(minutes=15) - need)) < timedelta(seconds=1)
