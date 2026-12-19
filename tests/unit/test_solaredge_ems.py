"""SolarEdge cloud readings: currentPowerFlow parsed in W or kW."""

import sys
from unittest.mock import MagicMock, Mock

import pytest


@pytest.fixture
def SolarEdge(monkeypatch):
    monkeypatch.setitem(sys.modules, "solaredge_modbus", MagicMock())
    monkeypatch.delitem(sys.modules, "TWCManager.EMS.SolarEdge", raising=False)
    from TWCManager.EMS.SolarEdge import SolarEdge

    return SolarEdge


@pytest.mark.parametrize(
    "unit, pv, load, generated, consumed",
    [
        ("W", 3100, 870, 3100.0, 870.0),
        ("kW", 3.1, 0.87, 3100.0, 870.0),
    ],
)
def test_cloud_power_flow_in_watts(
    SolarEdge, requests_mock, unit, pv, load, generated, consumed
):
    master = Mock()
    master.config = {
        "config": {},
        "sources": {"SolarEdge": {"enabled": True, "apiKey": "k", "siteID": "1"}},
    }
    requests_mock.get(
        "https://monitoringapi.solaredge.com/site/1/currentPowerFlow?api_key=k",
        json={
            "siteCurrentPowerFlow": {
                "unit": unit,
                "PV": {"currentPower": pv},
                "LOAD": {"currentPower": load},
            }
        },
    )

    solaredge = SolarEdge(master)

    assert solaredge.getGeneration() == generated
    assert solaredge.getConsumption() == consumed
    assert requests_mock.call_count == 1  # the second read is cached
