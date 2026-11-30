"""A numeric or default serverPort builds the HASS URL instead of killing the sender thread."""

from unittest.mock import Mock

import pytest

from TWCManager.Status.HASSStatus import HASSMessage, HASSStatus


@pytest.mark.parametrize("hass", [{}, {"serverPort": 8123}, {"serverPort": "8123"}])
def test_port(hass):
    master = Mock()
    master.config = {"status": {"HASS": hass}}
    status = HASSStatus(master)
    status.serverIP, status.apiKey, status.requests = "hass", "key", Mock()
    msg = HASSMessage(0, "sensor.twc_abcd_x", b"\xab\xcd", "x", "x", 1, "A")
    status.msgQueue = {msg.sensor: msg}
    status.sendingStatusToHASS(msg)
    url = status.requests.post.call_args.args[0]
    assert url == "http://hass:8123/api/states/sensor.twc_abcd_x"
