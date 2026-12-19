"""HTTPControl moves to the next port when its port is in use (#479)."""

import errno
from unittest.mock import Mock, patch

import pytest

from TWCManager.Control import HTTPControl as mod

BUSY = OSError(errno.EADDRINUSE, "Address already in use")
DENIED = OSError(errno.EACCES, "Permission denied")


@pytest.mark.parametrize(
    "failures, tried, serving",
    [
        ([], [8080], True),
        ([BUSY, BUSY], [8080, 8081, 8082], True),
        ([BUSY] * 10, list(range(8080, 8090)), False),
        ([DENIED], [8080], False),
    ],
    ids=["free", "two-busy", "all-ten-busy", "other-error-no-retry"],
)
def test_port_retry(failures, tried, serving):
    master = Mock()
    master.config = {"control": {"HTTP": {"enabled": True, "listenPort": 8080}}}
    httpd = Mock()
    ports = []

    def createServer(port, handler):
        ports.append(port)
        if len(ports) <= len(failures):
            raise failures[len(ports) - 1]
        return httpd

    with patch.object(mod, "createServer", createServer), patch.object(
        mod.threading, "Thread"
    ) as thread:
        control = mod.HTTPControl(master)

    assert ports == tried
    if serving:
        assert control.httpPort == tried[-1]
        thread.assert_called_once_with(target=httpd.serve_forever, daemon=True)
        master.releaseModule.assert_not_called()
    else:
        thread.assert_not_called()
        master.releaseModule.assert_called_once_with(
            "lib.TWCManager.Control", "HTTPControl"
        )
