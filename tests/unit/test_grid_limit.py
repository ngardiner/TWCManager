"""maxAmpsAllowedFromGrid held at the grid meter, for an EMS that reads one."""

import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from TWCManager.EMS.TeslaPowerwall2 import TeslaPowerwall2
from tests.unit.charging_helpers import real
from tests.unit.gen2_helpers import charging
from tests.unit.reconcile_helpers import Clock

URL = "https://192.168.1.100:443/api/meters/aggregates"
LIMIT = 41


def _meter(watts):
    return {
        "last_communication_time": "2026-12-28T00:04:00-05:00",
        "instant_power": watts,
        "instant_reactive_power": 0,
        "instant_apparent_power": abs(watts),
        "frequency": 60,
        "energy_exported": 0,
        "energy_imported": 0,
        "instant_average_voltage": 240,
        "instant_total_current": 0,
        "i_a_current": 0,
        "i_b_current": 0,
        "i_c_current": 0,
    }


class Site:
    """A master with one Gen2 car and a Powerwall 2 behind the grid meter."""

    def __init__(self, requests_mock, monkeypatch):
        self.clock = Clock(1766900000.0)
        monkeypatch.setattr(time, "time", self.clock)
        self.mock = requests_mock
        self.m = real()
        self.m.subtractChargerLoad = True
        self.m.config["sources"] = {
            "Powerwall2": {"enabled": True, "serverIP": "192.168.1.100"}
        }
        ref = TeslaPowerwall2(self.m)
        monkeypatch.setattr(TeslaPowerwall2, "batteryLevel", 80)
        self.m.registerModule({"name": "TeslaPowerwall2", "ref": ref, "type": "EMS"})
        self.car = charging(self.m, actual=0.0)

    def poll(self, amps, after=30, **meters):
        # The car at amps, and the Powerwall's meters or no answer from it
        self.clock.t += after
        self.car.reportedAmpsActual = amps
        if meters:
            self.mock.get(URL, json={k: _meter(w) for k, w in meters.items()})
        else:
            self.mock.get(URL, status_code=502)
        self.m.pollEMS()
        return self.m.getMaxAmpsForTargetGridUsage(LIMIT)


@pytest.fixture
def site(requests_mock, monkeypatch):
    s = Site(requests_mock, monkeypatch)
    # No earlier offer or wiring limit binds
    s.m.maxAmpsToDivideAmongSlaves = s.m.limitAmpsToDivideAmongSlaves = 80
    return s


def test_a_battery_charging_from_the_grid_takes_room_from_the_car(site):
    # Catches the limit held against load, which leaves out the battery.
    # 12700 W less the car's 30.4 A x 240 V is 5404 W, 22.52 A of 41
    amps = site.poll(30.4, site=12700, battery=-3120, load=9580, solar=0)
    assert amps == pytest.approx(18.48, abs=0.01)


def test_a_battery_discharging_gives_the_car_room(site):
    # Catches a meter that can only lower the limit, or one read as import
    # alone. 1200 W less the car's 7296 W is -25.4 A: 66.4 A of room
    amps = site.poll(30.4, site=1200, battery=8380, load=9580, solar=0)
    assert amps == pytest.approx(66.4, abs=0.01)
    # Exporting 2400 W with the car idle is 10 A more than the limit
    amps = site.poll(0, site=-2400, battery=0, load=600, solar=3000)
    assert amps == pytest.approx(51, abs=0.01)


def test_without_a_grid_reading_the_limit_holds_load_less_solar(site):
    # Catches a missing reading taken as 0 W from the grid: the answer has no
    # site meter. 9580 W less the car's 7296 W and 480 W of solar is 7.52 A
    amps = site.poll(30.4, load=9580, solar=480)
    assert amps == pytest.approx(33.48, abs=0.01)


@pytest.mark.parametrize("unread", [{}, {"importW": 0, "exportW": 0}])
def test_an_ems_with_no_grid_meter_is_held_to_load_less_solar(site, unread):
    # Catches importW and exportW that a module declares but never sets taken
    # as 0 W from the grid, and a module without them failing the poll
    ems = SimpleNamespace(
        getConsumption=lambda: 9580, getGeneration=lambda: 480, **unread
    )
    site.m.modules = {"t": {"name": "t", "ref": ems, "type": "EMS"}}
    site.car.reportedAmpsActual = 30.4
    site.m.pollEMS()
    amps = site.m.getMaxAmpsForTargetGridUsage(LIMIT)
    assert amps == pytest.approx(33.48, abs=0.01)


def test_a_car_that_starts_after_the_reading_adds_no_room(site):
    # Catches the car's draw now taken off an older reading, which looks like
    # a battery discharging and lifts the limit. 2400 W is 10 A of 41
    assert site.poll(0, site=2400, battery=0, load=2400, solar=0) == 31
    # A cached reading, then a Powerwall that stops answering
    meters = dict(site=2400, battery=0, load=2400, solar=0)
    assert site.poll(30.4, after=5, **meters) == 31
    assert site.poll(30.4, after=60) == 31


def test_green_charging_does_not_follow_the_battery(site):
    # Catches solar tracking moved onto the grid meter, where a battery's
    # discharge would pass for surplus. 4800 W of solar less 1200 W of house;
    # the 2400 W from the battery is not to be charged from
    site.poll(10, site=-3600, battery=2400, load=3600, solar=4800)
    assert site.m.getMaxAmpsForTargetGridUsage() == pytest.approx(15, abs=0.01)


def test_the_load_history_records_what_the_limit_is_held_against(site):
    # Catches late starts planned with no room set aside for a battery that
    # charges every night: 5404 W is 22.5 A, where the house drew 9.5 A
    site.poll(30.4, site=12700, battery=-3120, load=9580, solar=0)
    at = datetime(2026, 12, 28, 0, 4)
    site.m.chargeRequests.record(at.timestamp())
    tomorrow = at + timedelta(days=1)
    assert site.m.chargeRequests.pastLoad(tomorrow, tomorrow) == 22.5
