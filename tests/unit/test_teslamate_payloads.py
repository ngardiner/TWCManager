"""A TeslaMate payload that cannot be read is ignored: paho's network thread
runs the callback, and an exception there stops the feed until a restart."""

from unittest.mock import Mock

import pytest

from tests.unit.telemetry_helpers import VIN, teslamate  # noqa: F401


def send(tm, field, payload):
    tm.mqttMessage(None, None, Mock(topic="teslamate/cars/7/" + field, payload=payload))


@pytest.mark.parametrize(
    "field,attribute,bad,good,expected",
    [
        # TeslaMate publishes an empty voltage during a car software update
        ("charger_voltage", "voltage", b"", b"230", 230),
        ("latitude", "lat", b"nil", b"51.5", 51.5),
        ("charger_actual_current", "actualCurrent", b"\xff", b"16", 16),
    ],
)
def test_unreadable_payload_keeps_the_last_value_and_the_feed(
    teslamate, field, attribute, bad, good, expected  # noqa: F811
):
    tm, _, registry = teslamate
    car = registry.get(VIN)

    send(tm, field, good)
    send(tm, field, bad)
    assert car.latest(attribute).value == expected

    send(tm, "charge_limit_soc", b"80")
    assert car.latest("chargeLimit").value == 80
