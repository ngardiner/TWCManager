"""
Unit tests for TWCManager HTTPControl module.

Tests HTTP server control interface and request handling.
"""

import io
import json
import threading

import pytest
from unittest.mock import Mock, patch

from TWCManager.Control.HTTPControl import HTTPControl


@pytest.fixture
def make_master():
    def make(control):
        master = Mock()
        master.config = {"config": {}}
        if control is not None:
            master.config["control"] = control
        return master

    return make


@pytest.mark.parametrize(
    "control, released, port",
    [
        ({"HTTP": {"enabled": True, "listenPort": 8080}}, False, 8080),
        ({"HTTP": {"enabled": True}}, False, 8080),
        ({"HTTP": {"enabled": True, "listenPort": 65535}}, False, 65535),
        # A string port from hand-edited config is passed through unconverted.
        ({"HTTP": {"enabled": True, "listenPort": "9000"}}, False, "9000"),
        ({"HTTP": {"enabled": False, "listenPort": 8080}}, True, 8080),
        ({"HTTP": {"enabled": True, "listenPort": 0}}, True, 0),
        ({"HTTP": {"enabled": True, "listenPort": -1}}, True, -1),
        (None, True, 8080),
    ],
    ids=[
        "enabled",
        "default_port",
        "max_port",
        "string_port",
        "disabled",
        "port_zero",
        "port_negative",
        "no_control_section",
    ],
)
def test_init_loads_or_releases_module(make_master, control, released, port):
    master = make_master(control)
    with patch("TWCManager.Control.HTTPControl.createServer") as create:
        with patch("TWCManager.Control.HTTPControl.threading.Thread"):
            HTTPControl(master)
    assert master.releaseModule.called == released
    assert create.called != released
    if not released:
        assert create.call_args[0][0] == port


def test_server_startup_failure_releases_module(make_master):
    master = make_master({"HTTP": {"enabled": True, "listenPort": 8080}})
    with patch(
        "TWCManager.Control.HTTPControl.createServer", side_effect=OSError("boom")
    ):
        HTTPControl(master)
    master.releaseModule.assert_called_once()


class TestHTTPControlPostWithoutBody:
    """A POST without a Content-Length header reads an empty body (#666)."""

    def test_post_without_content_length(self):
        from TWCManager.Control.HTTPControl import CreateHTTPHandlerClass

        master = Mock()
        handler = CreateHTTPHandlerClass(master)
        request = Mock()
        request.path = "/api/saveSettings"
        request.fields = {}
        request.headers = {}
        request.rfile.read.return_value = b""
        request.do_API_POST = lambda: handler.do_API_POST(request)

        handler.do_POST(request)

        request.rfile.read.assert_called_with(0)
        master.queue_background_task.assert_called_with({"cmd": "saveSettings"})
        request.send_response.assert_called_with(204)


def _post(master, path, body):
    from TWCManager.Control.HTTPControl import CreateHTTPHandlerClass

    handler = object.__new__(CreateHTTPHandlerClass(master))
    handler.path, handler.headers = path, {"content-length": str(len(body))}
    handler.rfile, handler.wfile = io.BytesIO(body), io.BytesIO()
    handler.client_address = ("127.0.0.1", 0)
    handler.send_response = handler.send_header = handler.end_headers = Mock()
    handler.do_POST()


def test_the_form_and_the_api_store_the_same_monday_2230_to_0615_late_schedule():
    # Catches the form truncating times to the hour and being unable to set
    # flex start, and the form leaving the old per-day tree behind
    from TWCManager.TWCMaster import TWCMaster

    def stored(path, body):
        master = TWCMaster("AB", {"config": {"wiringMaxAmpsAllTWCs": 32}})
        master.settings["Schedule"] = {}
        _post(master, path, body)
        return master.settings

    form = stored(
        "/schedule/save",
        b"resumeGreenEnergy=09%3A00&scheduledAmpsMax=16"
        b"&startCommonChargeTime=22%3A30&endCommonChargeTime=06%3A15"
        b"&timing=late&enabledMondayChargeTime=on",
    )
    api = stored(
        "/api/setScheduledChargingSettings",
        json.dumps(
            {
                "enabled": True,
                "startingMinute": 1350,
                "endingMinute": 375,
                "monday": True,
                "amps": 16,
                "timing": "late",
            }
        ).encode(),
    )
    keys = ["Max", "StartHour", "EndHour", "DaysBitmap", "FlexStart"]
    keys = ["scheduledAmps" + k for k in keys]
    assert {k: form[k] for k in keys} == {k: api[k] for k in keys}
    assert form["scheduledAmpsStartHour"] == 22.5
    assert form["scheduledAmpsFlexStart"] == 1
    assert form["hourResumeTrackGreenEnergy"] == 9
    assert "Schedule" not in form


def test_schedule_minutes_read_back_as_set():
    # Stored as hours, 123 / 60 * 60 is 122.99999999999999
    from TWCManager.TWCMaster import TWCMaster

    master = TWCMaster("AB", {"config": {"wiringMaxAmpsAllTWCs": 32}})
    master.getModuleByName = Mock()
    master.getChargerLoad = master.getConsumption = master.getGeneration = Mock(
        return_value=0
    )
    body = {"enabled": True, "startingMinute": 123, "endingMinute": 245}
    body.update(amps=16, monday=True)
    _post(master, "/api/setScheduledChargingSettings", json.dumps(body).encode())
    schedule = master.getStatus()["ScheduledCharging"]
    assert (schedule["startingMinute"], schedule["endingMinute"]) == (123, 245)
