"""
When each car must start to finish by its deadline, planned jointly.

Cars that draw on one budget are planned together: taking deadlines in order,
the energy owed by every car due at or before a deadline must fit in that
budget's supply over the time left. Each car is also its own budget at its
full rate. The tightest of these sets how long a car can still wait.
"""

import datetime
from typing import Dict, FrozenSet, List, NamedTuple, Sequence, Tuple

from TWCManager.ChargeRules.Rule import Window, between

# Room for a slow start, a missed poll or a car that tapers near full
MARGIN = datetime.timedelta(minutes=15)


class Demand(NamedTuple):
    key: str  # vehicle key
    rule: str  # rule id
    opens: datetime.datetime  # window start
    deadline: datetime.datetime  # window end
    wattHours: float  # energy still owed by the deadline
    fullWatts: float  # the car's own maximum rate
    budgets: FrozenSet[str]  # names in `supply` it draws from


def _available(now, end, unavailable):
    span = between(now, end)
    for window in unavailable:
        overlap = between(max(now, window.start), min(end, window.end))
        if overlap > datetime.timedelta(0):
            span -= overlap
    return span


def _groups(owed, supply):
    for budget, watts in supply.items():
        if watts != float("inf"):
            yield [x for x in owed if budget in x.budgets], watts
    for key in {x.key for x in owed}:
        mine = [x for x in owed if x.key == key]
        yield mine, min(x.fullWatts for x in mine)


def slack(
    demands: List[Demand],
    supply: Dict[str, float],
    now: datetime.datetime,
    unavailable: Sequence[Window] = (),
) -> Dict[Tuple[str, str], datetime.timedelta]:
    """How long each (key, rule) can still wait. Zero or less: start now."""
    owed = [x for x in demands if x.wattHours > 0]
    result = {}
    for group, watts in _groups(owed, supply):
        for deadline in sorted({x.deadline for x in group}):
            due = [x for x in group if x.deadline <= deadline]
            # Each of a car's rules owes the energy to reach its own limit from
            # the same charge, so the car owes the largest of them, not the sum
            byCar = {}
            for x in due:
                byCar[x.key] = max(byCar.get(x.key, 0), x.wattHours)
            available = _available(now, deadline, unavailable)
            if watts > 0:
                need = datetime.timedelta(hours=sum(byCar.values()) / watts)
            else:
                need = available
            wait = available - MARGIN - need
            for x in due:
                pair = (x.key, x.rule)
                result[pair] = min(result.get(pair, wait), wait)
    # A car cannot start before its window opens, however late it is
    for x in owed:
        pair = (x.key, x.rule)
        result[pair] = max(result[pair], between(now, x.opens))
    return result


def heldWatts(
    wattHours: float,
    hours: float,
    fullWatts: float,
    minWatts: float,
    floor: float = 0.5,
) -> float:
    """The rate that lands on the deadline, between the floor and full."""
    if hours <= 0:
        return fullWatts
    return min(max(wattHours / hours, floor * fullWatts, minWatts), fullWatts)
