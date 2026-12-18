"""
Unit tests for TWCManager core module.

Note: lib/TWCManager/TWCManager.py is an executable entry point which starts
the application at import time, so it cannot be imported here. These tests
read what they need from the source directly instead.
"""

import ast
import logging
import os
import pytest
from unittest.mock import Mock

_LIB_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "lib"))


def _launcher_source():
    with open(os.path.join(_LIB_DIR, "TWCManager", "TWCManager.py")) as f:
        return f.read()


def _launcher_function(name, **globals):
    # TWCManager.py runs at import: one function is compiled from its source,
    # with the module globals it uses passed in
    path = os.path.join(_LIB_DIR, "TWCManager", "TWCManager.py")
    fn = next(
        n
        for n in ast.parse(_launcher_source()).body
        if isinstance(n, ast.FunctionDef) and n.name == name
    )
    ns = dict(globals)
    exec(compile(ast.Module(body=[fn], type_ignores=[]), path, "exec"), ns)
    return ns[name]


def _loop_source():
    # The serial loop: from the outer "while True:" to the shutdown
    source = _launcher_source()
    start = source.index("\nwhile True:")
    return source[start : source.index("shutdownRequested", start)]


class TestPIDFile:
    """The PID file falls back to /tmp when settingsPath isn't writable (#623)."""

    @pytest.mark.parametrize(
        "settings_writable, fallback_writable, written",
        [
            (True, True, "settings"),
            (False, True, "fallback"),
            (False, False, None),
        ],
    )
    def test_pid_file_location(
        self, tmp_path, settings_writable, fallback_writable, written
    ):
        settings = tmp_path / "settings"
        if not settings_writable:
            settings.write_text("")  # a file where the directory should be
        fallback = (
            tmp_path / ("tmp" if fallback_writable else "missing") / "TWCManager.pid"
        )
        (tmp_path / "tmp").mkdir()
        writePIDFile = _launcher_function("writePIDFile", os=os, logging=logging)

        path = writePIDFile(str(settings), fallback=str(fallback))

        expected = {
            "settings": settings / "TWCManager.pid",
            "fallback": fallback,
            None: None,
        }[written]
        assert path == (expected and str(expected))
        if expected:
            assert expected.read_text() == str(os.getpid())


class TestTokenRefreshTask:
    """Tesla tokens refresh on the background thread, never the serial loop (#690)."""

    def _run(self, carapi):
        master = Mock()
        master.getModuleByName.return_value = carapi
        refreshTokens = _launcher_function("refreshTokens")
        try:
            refreshTokens(master)
        except RuntimeError:
            pass
        return master

    @pytest.mark.parametrize("pending", [True, False])
    def test_refresh_tokens_task_requeues_itself(self, pending):
        carapi = Mock()
        carapi.listPending.return_value = pending
        master = self._run(carapi)
        carapi.refreshTokenIfNeeded.assert_called_once_with()
        assert carapi.loadList.call_count == (1 if pending else 0)
        master.queue_background_task.assert_called_once_with(
            {"cmd": "refreshTokens"}, delay=300
        )

    def test_a_raising_refresh_still_requeues(self):  # F10
        carapi = Mock()
        carapi.refreshTokenIfNeeded.side_effect = RuntimeError("boom")
        master = self._run(carapi)
        master.queue_background_task.assert_called_once_with(
            {"cmd": "refreshTokens"}, delay=300
        )

    def test_without_teslaapi_it_still_requeues(self):
        master = self._run(None)
        master.queue_background_task.assert_called_once_with(
            {"cmd": "refreshTokens"}, delay=300
        )

    def test_the_background_thread_runs_the_task(self):
        refresh = Mock()
        thread = _launcher_function(
            "background_tasks_thread", refreshTokens=refresh, logger=Mock()
        )
        master = Mock()
        master.getBackgroundTask.side_effect = [
            {"cmd": "refreshTokens"},
            KeyboardInterrupt,
        ]
        with pytest.raises(KeyboardInterrupt):
            thread(master)
        refresh.assert_called_once_with(master)

    def test_the_serial_loop_never_refreshes_tokens(self):
        src = _loop_source()
        assert "while True:" in src and "flushRS485" in src
        assert "refreshTokenIfNeeded" not in src
        assert "lastTeslaTokenRefreshCheck" not in src
