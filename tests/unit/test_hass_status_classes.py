"""HASS sensors carry the state_class Home Assistant needs for long-term statistics."""

from unittest.mock import Mock

import pytest

from TWCManager.Status.HASSStatus import HASSMessage, HASSStatus


def posted_attributes(unit):
    master = Mock()
    master.config = {}
    status = HASSStatus(master)
    status.serverIP, status.serverPort, status.apiKey = "hass", "8123", "key"
    status.requests = Mock()
    msg = HASSMessage(0, "sensor.twc_abcd_x", b"\xab\xcd", "x", "x", 1, unit)
    status.msgQueue = {msg.sensor: msg}
    status.sendingStatusToHASS(msg)
    return status.requests.post.call_args.kwargs["json"]["attributes"]


@pytest.mark.parametrize(
    "unit,device_class,state_class",
    [
        ("W", "power", "measurement"),
        ("kW", "power", "measurement"),
        ("kWh", "energy", "total_increasing"),
        ("A", "current", "measurement"),
        ("V", "voltage", "measurement"),
    ],
)
def test_classes(unit, device_class, state_class):
    attrs = posted_attributes(unit)
    assert (attrs["device_class"], attrs["state_class"]) == (device_class, state_class)
