"""
Charge rules and the windows they yield: real naive-local datetimes for each
occurrence, and the rule the old schedule settings describe.
"""

from datetime import datetime

import pytest

from TWCManager.ChargeRules.Rule import Rule, legacyRule, windows

MON, TUE, ALL = 1, 2, 0x7F
DAY_OF_MONTH = {"Sun": 4, "Mon": 5, "Tue": 6, "Wed": 7, "Thu": 8, "Fri": 9, "Sat": 10}


def at(text):
    # A naive local time in the week of Monday 2026-01-05
    day, hhmm = text.split()
    hour, minute = map(int, hhmm.split(":"))
    return datetime(2026, 1, DAY_OF_MONTH[day], hour, minute)


def R(timing, fromMinute, toMinute, days):
    return Rule(
        id="t", timing=timing, fromMinute=fromMinute, toMinute=toMinute, days=days
    )


def S(start, end, days, amps, flex=0):
    return {
        "scheduledAmpsStartHour": start,
        "scheduledAmpsEndHour": end,
        "scheduledAmpsDaysBitmap": days,
        "scheduledAmpsMax": amps,
        "scheduledAmpsFlexStart": flex,
    }


# fmt: off
@pytest.mark.parametrize("rule, now, expected", [
    # start, overnight, Monday only: active Mon 22:00 through Tue 05:00
    (R("start", 22*60, 5*60, MON), at("Mon 21:59"), [("Mon 22:00", "Tue 05:00")]),
    (R("start", 22*60, 5*60, MON), at("Tue 02:00"), [("Mon 22:00", "Tue 05:00")]),
    (R("start", 22*60, 5*60, MON), at("Tue 05:00"), []),            # end exclusive
    (R("start", 22*60, 5*60, MON), at("Tue 22:30"), []),            # Tuesday not enabled
    # late, deadline day names the morning
    (R("late", 20*60, 7*60, TUE), at("Mon 21:00"), [("Mon 20:00", "Tue 07:00")]),
    (R("late", None, 7*60, TUE), at("Mon 21:00"), [("Sun 07:00", "Tue 07:00")]),
    # daily deadline with no bound: every window opening within REACH is in view
    (R("late", None, 7*60, ALL), at("Mon 08:00"),
        [("Sun 07:00", "Tue 07:00"), ("Mon 07:00", "Wed 07:00"),
         ("Tue 07:00", "Thu 07:00"), ("Wed 07:00", "Fri 07:00")]),
    # equal ends: a full day
    (R("start", 6*60, 6*60, MON), at("Mon 12:00"), [("Mon 06:00", "Tue 06:00")]),
])
# fmt: on
def test_windows(rule, now, expected):
    assert [(w.start, w.end) for w in windows(rule, now)] == [
        (at(start), at(end)) for start, end in expected
    ]


# fmt: off
@pytest.mark.parametrize("settings, expected", [
    (S(22.5, 6.25, MON, 16, flex=1), ("late", 1350, 375, TUE)),      # a late window is named by its deadline day
    (S(22.5, 6.25, MON, 16, flex=0), ("start", 1350, 375, MON)),
    (S(1, 7, MON, 16, flex=1), ("late", 60, 420, MON)),              # same-day window: no shift
    (S(20, 7, 1 << 6, 16, flex=1), ("late", 1200, 420, MON)),        # Sunday wraps to Monday
    (S(20, -1, MON, 16), None), (S(20, 7, 0, 16), None), (S(20, 7, MON, 0), None),
    (S(0, 0, MON, 16), None),                                        # equal hours: no schedule
])
# fmt: on
def test_legacy_rule(settings, expected):
    rule = legacyRule(settings, 80)
    if expected is None:
        assert rule is None
    else:
        assert (rule.timing, rule.fromMinute, rule.toMinute, rule.days) == expected
