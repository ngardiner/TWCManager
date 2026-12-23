"""distributeEVSEPower admits points while their minimums fit, drawing
points first, then shares the power among them at one water level."""

from types import SimpleNamespace

import pytest

from TWCManager import TWCMaster as T
from TWCManager.ChargeRules.Requests import Hold
from TWCManager.EVSEInstance.EVSEInstance import EVSEInstance
from TWCManager.TWCMaster import TWCMaster
from TWCManager.Vehicle.Registry.VehicleRegistry import VehicleRegistry

V = 240


class Point(EVSEInstance):
    # A charging point at V volts, its limits in amps
    isReadOnly = False

    def __init__(self, key, low, high, drawing=True, controllers=("Gen2TWCs",)):
        self.vehicleKey = self.ID = key
        # Its own member, a TWC drawing 10 A or none
        self.wantsToCharge, self.localEndpoints = drawing, [self]
        self.reportedAmpsActual = 10 if drawing else 0
        self.minPower, self.maxPower = low * V, high * V
        self.controllers, self.currentVoltage = list(controllers), [V, 0, 0]
        self.target = None

    def setTargetPower(self, watts):
        self.target = watts


def _requests(holds):
    # holds: watts by car key
    holds = {k: Hold(w, None, "r") for k, w in holds.items()}
    return SimpleNamespace(
        holds=holds, heldWatts=lambda: sum(h.watts for h in holds.values())
    )


def _master(
    points, amps, gen3=None, willing=(), monkeypatch=None, holds={}, wiring=400
):
    # willing: the keys of the cars that would charge if started; holds:
    # watts by car key. Wiring for 400 A: no budget but the feed binds
    m = TWCMaster.__new__(TWCMaster)
    m.config = {
        "config": {
            "defaultVoltage": V,
            "numberOfPhases": 1,
            "wiringMaxAmpsAllTWCs": wiring,
        }
    }
    m.chargeRequests = _requests(holds)
    m.vehicleRegistry = VehicleRegistry(m.config)
    for key in willing:
        m.vehicleRegistry.getOrCreate(key, "t")
    if monkeypatch:
        monkeypatch.setattr(T, "wouldCharge", lambda m, v: v.key in willing)
    m.getModuleByName = lambda n: gen3 if n == "Gen3TWCs" else None
    m.getVoltageMeasurement = lambda: (V, 1)
    m.chargingPoints = lambda: points
    m.maxAmpsToDivideAmongSlaves = m.limitAmpsToDivideAmongSlaves = amps
    m.distributeEVSEPower()
    return m


def amps(points):
    return [round(p.target / V, 6) for p in points]


def test_each_point_at_its_maximum_when_the_total_is_more_than_enough():
    points = [Point("a", 5, 30), Point("b", 5, 12), Point("c", 5, 20)]
    _master(points, 100)
    assert amps(points) == [30, 12, 20]


def test_a_gen3_and_a_car_share_at_one_level():
    gen3, car = Point("g", 16, 48), Point("v", 5, 32)
    _master([gen3, car], 30)
    assert amps([gen3, car]) == [16, 14]


def test_a_gen3_and_two_cars_share_at_one_level():
    points = [Point("g", 16, 48), Point("v", 5, 32), Point("w", 5, 32)]
    _master(points, 40)
    assert amps(points) == [16, 12, 12]


def test_a_capped_point_leaves_the_rest_to_the_other():
    a, b = Point("a", 6, 16), Point("b", 6, 48)
    _master([a, b], 48)
    assert amps([a, b]) == [16, 32]


A, B = "5YJ3E1EA1KF00000A", "5YJ3E1EA1KF00000B"


def test_a_minimum_that_does_not_fit_wastes_no_share(monkeypatch):
    # EVSE A (6-32) and EVSE B (20-32) at 25 A, each with a car that would
    # charge: one is admitted and takes it all. Neither drawing, point
    # order decides
    for first in (A, B):
        a, b = Point(A, 6, 32, False), Point(B, 20, 32, False)
        points = [a, b] if first == A else [b, a]
        m = _master(points, 25, willing=(A, B), monkeypatch=monkeypatch)
        assert amps(points) == [25, 0] and m.admission == {first}


def test_with_no_car_that_would_charge_nothing_is_admitted(monkeypatch):
    a, b = Point(A, 6, 32, False), Point(B, 20, 32, False)
    m = _master([a, b], 25, monkeypatch=monkeypatch)
    assert amps([a, b]) == [0, 0]
    # Either minimum fits, not both: the first takes the room
    assert m.admission == {A}


def test_the_drawing_point_keeps_its_seat(monkeypatch):
    for drawing in (A, B):
        a, b = Point(A, 6, 32, drawing == A), Point(B, 20, 32, drawing == B)
        m = _master([a, b], 25, willing=(A, B), monkeypatch=monkeypatch)
        assert amps([a, b]) == ([25, 0] if drawing == A else [0, 25])
        assert m.admission == {drawing}


def test_a_gen3_budget_binds_its_units_as_a_group():
    # Two Gen3 units on a 32 A circuit and a car, at 60 A: the units share
    # their 32, and the car takes the rest up to its maximum
    class Gen3:
        maxPower = 32 * V

    g = [Point("g%d" % i, 6, 48, controllers=["Gen3TWCs"]) for i in range(2)]
    car = Point("v", 5, 32, controllers=["VehicleEndpoints"])
    _master(g + [car], 60, Gen3())
    assert amps(g + [car]) == [16, 16, 28]


def test_a_budget_that_fits_only_one_minimum_admits_one():
    class Gen3:
        maxPower = 10 * V

    g = [Point("g%d" % i, 6, 48, controllers=["Gen3TWCs"]) for i in range(2)]
    g[1].reportedAmpsActual = 0
    _master(g, 60, Gen3())
    assert amps(g) == [10, 0]
    # Both drawing: the second is held at its minimum, counted in the budget,
    # while the hold decides
    g[1].reportedAmpsActual = 10
    _master(g, 60, Gen3())
    assert amps(g) == [6, 6]


def test_minimums_held_past_a_budget_leave_the_car_beside_them_served():
    # Two drawing Gen3 units on a circuit that fits one minimum: the second
    # is held at its minimum past the budget. The car-side point draws
    # nothing from that budget, so it shares the rest
    class Gen3:
        maxPower = 10 * V

    g = [Point("g%d" % i, 6, 48, controllers=["Gen3TWCs"]) for i in range(2)]
    car = Point("v", 5, 32, controllers=["VehicleEndpoints"])
    _master(g + [car], 60, Gen3())
    assert amps(g + [car]) == [6, 6, 32]


def test_a_car_side_arrival_never_evicts_a_drawing_gen2_car(monkeypatch):
    # A Gen2 car drawing (6 A minimum), a car-side arrival that would
    # charge (5 A), later in point order and earlier: at 11 A both fit,
    # 6 / 5; at 10 A the arrival waits and the Gen2 car keeps all 10
    for arrivalFirst in (False, True):
        gen2 = Point(A, 6, 32)
        car = Point(B, 5, 32, False, controllers=["VehicleEndpoints"])
        points = [car, gen2] if arrivalFirst else [gen2, car]
        m = _master(points, 11, willing=(B,), monkeypatch=monkeypatch)
        assert amps([gen2, car]) == [6, 5] and m.admission == {A, B}
        m = _master(points, 10, willing=(B,), monkeypatch=monkeypatch)
        assert amps([gen2, car]) == [10, 0] and m.admission == {A}


def test_the_drawing_car_keeps_its_seat_as_power_wavers_at_the_edge(monkeypatch):
    # Two cars of 6 A minimum, either of which fits, never both: the power
    # wavers under 12 A. Each pass sees what the last one offered: B,
    # drawing, keeps its seat though A comes first in point order
    a, b = Point(A, 6, 32, False), Point(B, 6, 32, True)
    seats = []
    for n in range(20):
        power = (11, 6, 9.5, 7)[n % 4]
        _master([a, b], power, willing=(A, B), monkeypatch=monkeypatch)
        for p in (a, b):
            p.reportedAmpsActual = 10 if p.target else 0
        seats.append(tuple(bool(p.target) for p in (a, b)))
    assert seats == [(False, True)] * 20


@pytest.mark.parametrize("kind", ["VehicleEndpoints", "Gen3TWCs"])
def test_an_arrival_gets_only_what_the_others_draw_leaves(kind):
    # A draws all 48 A when B's car arrives. Each is given 24 A at once, but
    # A's car takes a while to ramp down: until it has, B gets only what A's
    # draw leaves, never less than its minimum. The 48 A is the policy's for
    # car-side points, the Gen3 circuit's for units
    class Gen3:
        maxPower = 48 * V

    a, b = (Point(k, 6, 48, controllers=[kind]) for k in "ab")
    a.reportedAmpsActual, b.reportedAmpsActual = 48, 0
    feed = 48 if kind == "VehicleEndpoints" else 100
    seen = []
    for draw in (48, 40, 30, 24):
        a.reportedAmpsActual = draw
        _master([a, b], feed, Gen3())
        seen.append(amps([a, b]))
    assert seen == [[24, 6], [24, 8], [24, 18], [24, 24]]


def test_a_held_car_keeps_its_rate_and_the_other_gets_what_is_left():
    # 16 A to share, neither drawing yet. Unheld they would take 8 A each.
    # a, though listed last, is held at 12 A and seated first: only 4 A is
    # left, under b's 5 A minimum, so b is not admitted and a takes all 16
    a, b = Point("a", 5, 32), Point("b", 5, 32)
    a.reportedAmpsActual = b.reportedAmpsActual = 0
    _master([b, a], 16, holds={"a": 12 * V})
    assert amps([a, b]) == [16, 0]


@pytest.mark.parametrize("supply, expected", [(30, [20, 10]), (50, [25, 25])])
def test_a_held_car_keeps_its_rate_and_shares_in_surplus_above_it(supply, expected):
    # The hold is a floor, not a cap
    a, b = Point("a", 5, 32), Point("b", 5, 32)
    _master([a, b], supply, holds={"a": 20 * V})
    assert amps([a, b]) == expected


def test_holds_that_exceed_the_supply_share_it_rather_than_shut_one_car_out():
    # The wiring caps the supply below the held 32 A
    a, b = Point("a", 5, 32), Point("b", 5, 32)
    _master([a, b], 0, holds={"a": 16 * V, "b": 16 * V}, wiring=24)
    assert amps([a, b]) == [12, 12]


def test_held_cars_given_just_their_total_are_both_seated():
    # The supply is the held watts in amps, and back: a rounding of the
    # total must not leave the second car an ulp short of its floor
    a, b = Point("a", 5, 32), Point("b", 5, 32)
    a.reportedAmpsActual = b.reportedAmpsActual = 0
    _master([a, b], 4040 / V, holds={"a": 1540, "b": 2500})
    assert [round(p.target) for p in (a, b)] == [1540, 2500]


def test_holds_at_minimums_a_budget_cannot_fit_raise_nothing():
    # Two Gen3 units held at their 6 A minimums on a 10 A circuit: no part
    # above a minimum to scale, and the car beside them is still served
    class Gen3:
        maxPower = 10 * V

    g = [Point("g%d" % i, 6, 48, controllers=["Gen3TWCs"]) for i in range(2)]
    car = Point("v", 5, 32, controllers=["VehicleEndpoints"])
    _master(g + [car], 60, Gen3(), holds={"g0": 6 * V, "g1": 6 * V})
    assert amps(g + [car]) == [6, 6, 32]


def test_a_hold_on_a_gen3_draws_on_its_own_budget():
    # a on a Gen3 held at 20 A, b on 12 A of Gen2 wiring waiting to start,
    # 20 A offered: a's hold is weighed against its own circuit, not wiring
    # it does not use, so it keeps all 20 A. Each car is planned against its
    # own circuit only
    class Gen3:
        maxPower = 32 * V

    a = Point("a", 6, 48, controllers=["Gen3TWCs"])
    b = Point("b", 5, 32)
    b.reportedAmpsActual = 0
    m = _master([a, b], 20, Gen3(), holds={"a": 20 * V}, wiring=12)
    assert amps([a, b]) == [20, 0]
    assert [m.pointFacts[k].budgets for k in "ab"] == [{"Gen3TWCs"}, {"Gen2TWCs"}]


@pytest.mark.parametrize(
    "held, grid, limit, expected",
    [
        (20, None, 0, 20),  # the held total raises the policy's 0
        # A green policy lifts the limit to the wiring; the grid allowance
        # still caps held cars
        (20, 16, 400, 16),
    ],
)
def test_supply_is_raised_to_the_held_total_within_the_grid_allowance(
    held, grid, limit, expected
):
    m = TWCMaster.__new__(TWCMaster)
    m.config = {"config": {"wiringMaxAmpsAllTWCs": 400}}
    m.getVoltageMeasurement = lambda: (V, 1)
    m.chargeRequests = _requests({"a": held * V} if held else {})
    m.maxAmpsToDivideAmongSlaves, m.limitAmpsToDivideAmongSlaves = 0, limit
    m.gridAllowanceAmps = grid
    assert m.getMaxAmpsToDivideAmongSlaves() == expected
