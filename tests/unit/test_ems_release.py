"""
Every EMS module unloads itself (master.releaseModule) when it is disabled or
missing the setting it cannot work without, and stays loaded otherwise. A
module whose guard is dropped or reads the wrong config key would stay loaded
and poll a nonexistent device forever.
"""

import importlib
import sys
from unittest.mock import MagicMock, Mock

import pytest

# (module, config section, section contents, expected to be released)
CASES = [
    ("DSMR", "DSMR", {"enabled": False}, True),
    ("DSMR", "DSMR", {"enabled": True, "serialPort": "/dev/ttyUSB0"}, False),
    ("Efergy", "Efergy", {"enabled": False}, True),
    ("Efergy", "Efergy", {"enabled": True, "token": None}, True),
    ("Efergy", "Efergy", {"enabled": True, "token": "abc"}, False),
    ("EmonCMS", "EmonCMS", {"enabled": False}, True),
    ("EmonCMS", "EmonCMS", {"enabled": True, "serverIP": None}, True),
    ("EmonCMS", "EmonCMS", {"enabled": True, "serverIP": "emoncms.local"}, False),
    ("Enphase", "Enphase", {"enabled": False}, True),
    (
        "Enphase",
        "Enphase",
        {
            "enabled": True,
            "apiKey": None,
            "userID": None,
            "systemID": None,
            "serverIP": None,
            "serverPort": None,
        },
        True,
    ),
    (
        "Enphase",
        "Enphase",
        {"enabled": True, "apiKey": "k", "userID": "u", "systemID": "s"},
        False,
    ),
    (
        "Enphase",
        "Enphase",
        {"enabled": True, "serverIP": "10.0.0.2", "serverPort": 80},
        False,
    ),
    ("Growatt", "Growatt", {"enabled": False}, True),
    ("Growatt", "Growatt", {"enabled": True, "username": "u", "password": None}, True),
    ("Growatt", "Growatt", {"enabled": True, "username": "u", "password": "p"}, False),
    ("IotaWatt", "IotaWatt", {"enabled": False}, True),
    ("IotaWatt", "IotaWatt", {"enabled": True, "serverIP": None}, True),
    ("IotaWatt", "IotaWatt", {"enabled": True, "serverIP": "10.0.0.2"}, False),
    ("OpenHab", "openHAB", {"enabled": False}, True),
    ("OpenHab", "openHAB", {"enabled": True, "serverIP": None}, True),
    ("OpenHab", "openHAB", {"enabled": True, "serverIP": "openhab.local"}, False),
    ("OpenWeatherMap", "OpenWeatherMap", {"enabled": False}, True),
    ("OpenWeatherMap", "OpenWeatherMap", {"enabled": True, "APIKey": None}, True),
    ("OpenWeatherMap", "OpenWeatherMap", {"enabled": True, "APIKey": "k"}, False),
    ("SmartMe", "SmartMe", {"enabled": False}, True),
    (
        "SmartMe",
        "SmartMe",
        {"enabled": True, "username": None, "password": None},
        True,
    ),
    ("SolarLog", "SolarLog", {"enabled": False}, True),
    ("SolarLog", "SolarLog", {"enabled": True, "serverIP": None}, True),
    ("SolarLog", "SolarLog", {"enabled": True, "serverIP": "10.0.0.2"}, False),
    ("TED", "TED", {"enabled": False}, True),
    ("TED", "TED", {"enabled": True, "serverIP": None}, True),
    ("TED", "TED", {"enabled": True, "serverIP": "10.0.0.2"}, False),
    ("TeslaPowerwall2", "Powerwall2", {"enabled": False}, True),
    ("TeslaPowerwall2", "Powerwall2", {"enabled": True, "serverIP": None}, True),
    ("TeslaPowerwall2", "Powerwall2", {"enabled": True, "serverIP": "10.0.0.2"}, False),
    ("URL", "URL", {"enabled": False}, True),
    ("URL", "URL", {"enabled": True, "url": None}, True),
    ("URL", "URL", {"enabled": True, "url": "http://example.com/power"}, False),
    ("Kostal", "Kostal", {"enabled": False}, True),
    ("Kostal", "Kostal", {"enabled": True, "serverIP": None}, True),
    ("Kostal", "Kostal", {"enabled": True, "serverIP": "10.0.0.2"}, False),
    ("SolarEdge", "SolarEdge", {"enabled": False}, True),
    (
        "SolarEdge",
        "SolarEdge",
        {"enabled": True, "apiKey": "k", "siteID": "s"},
        False,
    ),
    (
        "SolarEdge",
        "SolarEdge",
        {
            "enabled": True,
            "inverterHost": "10.0.0.2",
            "inverterPort": 1502,
            "smartMeters": [{"name": "Meter1", "type": "consumption"}],
        },
        False,
    ),
    # A smart meter without a type cannot be read.
    (
        "SolarEdge",
        "SolarEdge",
        {
            "enabled": True,
            "inverterHost": "10.0.0.2",
            "inverterPort": 1502,
            "smartMeters": [{"name": "Meter1"}],
        },
        True,
    ),
    ("ScenarioEMS", "ScenarioEMS", {"enabled": False}, True),
    (
        "ScenarioEMS",
        "ScenarioEMS",
        {"enabled": True, "scenarioFile": "/nonexistent/scenario.json"},
        True,
    ),
    ("P1Monitor", "P1Monitor", {"serverIP": None}, True),
    ("P1Monitor", "P1Monitor", {"serverIP": "10.0.0.2"}, False),
    ("P1Monitor", "P1Monitor", {"serverIP": "10.0.0.2", "samples": 11}, True),
    ("P1Monitor", "P1Monitor", {"serverIP": "10.0.0.2", "samples": 0}, True),
]


@pytest.mark.parametrize("module,section,settings,released", CASES)
def test_release_on_disabled_or_missing_config(
    monkeypatch, module, section, settings, released
):
    # SolarEdge imports a Modbus library that may be unusable on the test host.
    monkeypatch.setitem(sys.modules, "solaredge_modbus", MagicMock())
    mod = importlib.import_module("TWCManager.EMS." + module)
    # P1Monitor unloads itself unless scipy is importable.
    if module == "P1Monitor":
        monkeypatch.setattr(mod, "scipy", MagicMock(), raising=False)
    if module == "Kostal":
        client = MagicMock()
        client.open.return_value = True
        client.is_open.return_value = True
        client.read_holding_registers.return_value = [0] * 32
        monkeypatch.setattr(mod, "ModbusClient", MagicMock(return_value=client))

    master = Mock()
    master.config = {"config": {}, "sources": {section: settings}}
    getattr(mod, module)(master)

    if released:
        master.releaseModule.assert_called_once()
    else:
        master.releaseModule.assert_not_called()
