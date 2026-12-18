import copy
import json
from unittest.mock import Mock

import pytest

from tests.unit.live_helpers import callAPI


@pytest.mark.parametrize(
    "config, survivors",
    [
        # Last key in its object: no trailing comma follows the value.
        (
            {"control": {"MQTT": {"username": "twc", "password": "SECRET-last"}}},
            {"control": {"MQTT": {"username": "twc"}}},
        ),
        (
            {"sources": {"HASS": {"serverIP": "1.2.3.4", "apiKey": "SECRET-ak"}}},
            {"sources": {"HASS": {"serverIP": "1.2.3.4"}}},
        ),
        # First and middle positions.
        (
            {"status": {"MQTT": {"password": "SECRET-first", "brokerIP": "b"}}},
            {"status": {"MQTT": {"brokerIP": "b"}}},
        ),
        (
            {"a": {"enabled": True, "password": "SECRET-mid", "topic": "t"}},
            {"a": {"enabled": True, "topic": "t"}},
        ),
        # Escaped quotes and a comma inside the value.
        (
            {"a": {"password": 'SECRET-q", "LEAK', "port": 1}},
            {"a": {"port": 1}},
        ),
        # Nested inside a list.
        (
            {"a": {"items": [{"token": "SECRET-list", "id": 7}]}},
            {"a": {"items": [{"id": 7}]}},
        ),
        # Every other secret the shipped config.json carries.
        (
            {
                "sources": {
                    "Amber": {"enabled": False, "token": "SECRET-amber"},
                    "Enphase": {"APIKey": "SECRET-enph", "userID": "u1"},
                },
                "logging": {"Sentry": {"DSN": "SECRET-dsn", "enabled": True}},
                "vehicle": {
                    "teslaFleetTelemetryMQTT": {
                        "mqtt_user": "mu",
                        "mqtt_pass": "SECRET-mqtt",
                    },
                    "HomeAssistant": {"url": "h", "longLivedToken": "SECRET-ha"},
                    "TeslaMate": {
                        "syncTokens": False,
                        "db_user": "tm",
                        "db_pass": "SECRET-db",
                        "encryption_key": "SECRET-enc",
                    },
                },
                "config": {"teslaApiClientSecret": "SECRET-client", "x": 1},
            },
            {
                "sources": {
                    "Amber": {"enabled": False},
                    "Enphase": {"userID": "u1"},
                },
                "logging": {"Sentry": {"enabled": True}},
                "vehicle": {
                    "teslaFleetTelemetryMQTT": {"mqtt_user": "mu"},
                    "HomeAssistant": {"url": "h"},
                    "TeslaMate": {"syncTokens": False, "db_user": "tm"},
                },
                "config": {"x": 1},
            },
        ),
    ],
)
def test_get_config_hides_secrets(config, survivors):
    master = Mock()
    master.config = config
    before = copy.deepcopy(config)

    status, _, body = callAPI(master, "/api/getConfig")

    assert status == 200
    assert b"SECRET" not in body and b"LEAK" not in body
    assert json.loads(body) == survivors
    # The running config keeps its secrets; only the response drops them.
    assert master.config == before
