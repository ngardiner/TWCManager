"""
The late-start planner: how long each car can still wait and still finish by
its deadline, alone and sharing a supply, and the rate that lands on time.
"""

from datetime import datetime, timedelta

import pytest

from TWCManager.ChargeRules.Planner import Demand, heldWatts, slack
from TWCManager.ChargeRules.Rule import Window

NOW = datetime(2026, 1, 5, 22, 0)
W = 7200.0  # one car's full rate


def h(hours):
    return NOW + timedelta(hours=hours)


def d(key, deadlineHour, kwh, opens=0, budgets=("wiring",), full=W, rule="r"):
    # Times are hours from NOW
    return Demand(
        key=key,
        rule=rule,
        opens=h(opens),
        deadline=h(deadlineHour),
        wattHours=kwh * 1000,
        fullWatts=full,
        budgets=frozenset(budgets),
    )


def inHours(result):
    return {key: wait / timedelta(hours=1) for key, wait in result.items()}


@pytest.mark.parametrize(
    "demands, supply, expected",
    [
        # one car alone: deadline - need - margin  (9 h - 2 h - 0.25 h)
        ([d("a", 9, 14.4)], {"wiring": 7200}, {"a": 6.75}),
        # a supply wider than the car: the car's own rate sets its start
        ([d("a", 9, 14.4)], {"wiring": 14400}, {"a": 6.75}),
        # two cars, one deadline, one supply: both must start when the pair no longer fits
        ([d("a", 9, 14.4), d("b", 9, 14.4)], {"wiring": 7200}, {"a": 4.75, "b": 4.75}),
        # different deadlines: the later car is not dragged forward by the earlier
        ([d("a", 5, 14.4), d("b", 12, 14.4)], {"wiring": 7200}, {"a": 2.75, "b": 7.75}),
        # separate budgets: no joint constraint
        (
            [d("a", 9, 14.4, budgets=("gen2",)), d("b", 9, 14.4, budgets=("gen3",))],
            {"gen2": 7200, "gen3": 7200},
            {"a": 6.75, "b": 6.75},
        ),
        # need longer than the window: due as soon as it opens, not before
        ([d("a", 9, 100, opens=2)], {"wiring": 7200}, {"a": 2.0}),
        # nothing owed: not in the result
        ([d("a", 9, 0)], {"wiring": 7200}, {}),
    ],
)
def test_slack_in_hours(demands, supply, expected):
    result = slack(demands, supply, NOW)
    assert inHours(result) == {(k, "r"): v for k, v in expected.items()}


def test_slack_counts_a_cars_energy_once_across_its_rules():
    # 7.2 kWh by 5 h and 14.4 kWh (to a higher limit) by 9 h: the car owes
    # 14.4 kWh by 9 h in all, not 21.6
    demands = [d("a", 5, 7.2, rule="r1"), d("a", 9, 14.4, rule="r2")]
    result = inHours(slack(demands, {"wiring": 7200}, NOW))
    assert result == {("a", "r1"): 3.75, ("a", "r2"): 6.75}


def test_slack_counts_only_available_time():
    # 3 h of no supply before the deadline pulls the start 3 h earlier
    result = slack(
        [d("a", 9, 14.4)], {"wiring": 7200}, NOW, unavailable=[Window(h(4), h(7))]
    )
    assert inHours(result) == {("a", "r"): 3.75}


@pytest.mark.parametrize(
    "wh, hours, expected",
    [
        (7200, 2, 3600),  # exactly at the default floor
        (7200, 4, 3600),  # would be 1800: clamped up to half
        (7200, 0.5, 7200),  # would be 14400: clamped to full
        (7200, 0, 7200),  # past the deadline
    ],
)
def test_held_watts(wh, hours, expected):
    assert heldWatts(wh, hours, 7200, minWatts=1440) == expected
