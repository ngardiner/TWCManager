"""
Unit tests for TWCManager HTTPControl module.

Tests HTTP server control interface and request handling.
"""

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
