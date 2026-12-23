"""
A charge rule and the windows it yields.

Windows are naive local datetimes built from a date and a time of day, so a
deadline stays at its wall-clock time across a daylight-saving change; the
window around it is simply an hour shorter or longer that night, so time
between two of them is measured with between().
"""

import datetime
import math
from dataclasses import dataclass
from typing import List, NamedTuple, Optional

DAY = datetime.timedelta(days=1)
# As far as a price forecast reaches, and long enough for a slow circuit
REACH = datetime.timedelta(hours=48)
# The days bitmap's bits, Monday bit 0
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def between(a: datetime.datetime, b: datetime.datetime) -> datetime.timedelta:
    """The real time from a to b, naive local datetimes, across a clock change."""
    return b.astimezone() - a.astimezone()


def number(value, default=None):
    # A finite float, else default: a hand-edited setting must not raise
    try:
        value = float(value)
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) else default


@dataclass(frozen=True)
class Rule:
    id: str
    timing: str  # "start" | "late" | "cheap"
    fromMinute: Optional[int]  # minutes after local midnight
    toMinute: Optional[int]
    days: int = 0  # weekly bitmap, Monday bit 0
    date: Optional[datetime.date] = None  # once
    car: Optional[str] = None  # VIN; None is every car
    limit: Optional[int] = None  # None is the car's own
    amps: Optional[float] = None  # None is all the install allows
    created: Optional[datetime.datetime] = None


class Window(NamedTuple):
    start: datetime.datetime  # naive local
    end: datetime.datetime


def _at(day, minute):
    return datetime.datetime.combine(day, datetime.time(minute // 60, minute % 60))


def _window(rule, day):
    # The day belongs to the anchor, a start rule's start or a late rule's
    # end; the other bound is the nearest such time of day on the far side
    # of it, which with equal ends is a full day away.
    start, end = _at(day, rule.fromMinute or 0), _at(day, rule.toMinute)
    if rule.timing == "start":
        return Window(start, end + DAY * (rule.toMinute <= rule.fromMinute))
    if rule.fromMinute is None:
        return Window(end - REACH, end)
    return Window(start - DAY * (rule.fromMinute >= rule.toMinute), end)


def windows(rule: Rule, now: datetime.datetime) -> List[Window]:
    """Windows with end > now and start <= now + REACH, by end."""
    if rule.toMinute is None or (rule.timing == "start" and rule.fromMinute is None):
        return []
    # No window is longer than REACH, so anchors from a day before today to
    # REACH past the furthest start in view cover every candidate.
    today = now.date()
    found = []
    for offset in range(-1, 2 * REACH.days + 1):
        day = today + offset * DAY
        if not rule.days & (1 << day.weekday()):
            continue
        window = _window(rule, day)
        if window.end > now and window.start <= now + REACH:
            found.append(window)
    return sorted(found, key=lambda w: w.end)


def legacyRule(settings: dict, limit) -> Optional[Rule]:
    """The rule the old schedule keys describe, id "legacy", or None. It
    takes limit as its own only from 50 to 100."""
    amps = number(settings.get("scheduledAmpsMax"), 0)
    startHour = number(settings.get("scheduledAmpsStartHour"), -1)
    endHour = number(settings.get("scheduledAmpsEndHour"), -1)
    days = int(number(settings.get("scheduledAmpsDaysBitmap"), 0)) & 0x7F
    flex = bool(int(number(settings.get("scheduledAmpsFlexStart"), 0)))
    if amps <= 0 or startHour < 0 or endHour < 0 or not days:
        return None
    fromMinute = round(startHour % 24 * 60) % (24 * 60)
    toMinute = round(endHour % 24 * 60) % (24 * 60)
    # Equal hours are no schedule, not a full day
    if fromMinute == toMinute:
        return None
    timing = "start"
    if flex:
        timing = "late"
        # These days named the day the window opens; a late rule's day is
        # its deadline's, which is the next day when the window crosses midnight.
        if toMinute <= fromMinute:
            days = ((days << 1) | (days >> 6)) & 0x7F
    try:
        limit = limit if 50 <= limit <= 100 else None
    except TypeError:
        limit = None
    return Rule(
        id="legacy",
        timing=timing,
        fromMinute=fromMinute,
        toMinute=toMinute,
        days=days,
        limit=limit,
        amps=amps,
    )
