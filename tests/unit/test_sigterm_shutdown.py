import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time

import pytest
import yaml

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Regression test for a live incident: `systemctl restart` hung 90 s until
# SIGKILL because a module left a non-daemon threading.Timer running, which
# Python joins at interpreter exit. TWCManager now ends with os._exit(0).

BOOT = """
import runpy, threading
threading.Timer(3600, lambda: None).start()  # non-daemon, like a buggy module
runpy.run_module("TWCManager.TWCManager", run_name="__main__")
"""

# The wall clock steps forward 1000 s during the main loop's first pass, as
# when NTP first sets the clock of a Raspberry Pi, which has no RTC.
CLOCK_STEP = """
import logging, time
wallClock, offset = time.time, [0]
time.time = lambda: wallClock() + offset[0]
callHandlers = logging.Logger.callHandlers
def hook(self, record):
    if "Linkready1" in str(record.msg):
        offset[0] = 1000
    return callHandlers(self, record)
logging.Logger.callHandlers = hook
"""

# SIGTERM arrives while the main thread is inside a logging hook, the first
# time it logs TRIGGER. With SWALLOW the hook drops every exception, as
# sentry_sdk's breadcrumb hook does.
SIGTERM_WHILE_LOGGING = """
import logging, os, signal, threading, time
fired = []
callHandlers = logging.Logger.callHandlers
def hook(self, record):
    try:
        if TRIGGER in str(record.msg) and not fired and threading.current_thread() is threading.main_thread():
            fired.append(1)
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(0.05)
    except BaseException:
        if not SWALLOW:
            raise
    return callHandlers(self, record)
logging.Logger.callHandlers = hook
"""

# The wall clock steps by STEP seconds half a second after the first slave
# heartbeat, while the loop waits for the rest of a cut-off message.
CLOCK_STEP_MID_MESSAGE = """
import gc, logging, threading, time
wallClock, offset = time.time, [0]
time.time = lambda: wallClock() + offset[0]
def step():
    offset[0] = STEP
    print("CLOCK STEPPED", flush=True)
callHandlers, heard = logging.Logger.callHandlers, []
def hook(self, record):
    if str(record.msg).startswith("SHB") and not heard:
        heard.append(1)
        dummy = next(o for o in gc.get_objects() if type(o).__name__ == "Dummy")
        dummy.msgBuffer += bytes([0xC0, 0xFD])
        threading.Timer(0.5, step).start()
    return callHandlers(self, record)
logging.Logger.callHandlers = hook
"""


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _load_config(path):
    text = ""
    with open(path) as f:
        for line in f:
            if line.lstrip().startswith(("//", "#")):
                text += "\n"
            else:
                text += line.replace("\t", " ").split("#")[0]
    return yaml.safe_load(text)


def _retarget(node, tmp):
    """Point any /tmp/twcmanager path at tmp; give listenPort a free port."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "listenPort":
                node[k] = _free_port()
            else:
                node[k] = _retarget(v, tmp)
    elif isinstance(node, list):
        return [_retarget(v, tmp) for v in node]
    elif isinstance(node, str) and node.startswith("/tmp/twcmanager"):
        return str(tmp) + node[len("/tmp/twcmanager") :]
    return node


def _runThenSigterm(
    tmp_path, configure=None, settle=0.0, prelude="", sig=signal.SIGTERM
):
    """Boot TWCManager on the test config, let the main loop run for settle
    seconds, send it sig and return (exit code, output). A prelude that sends
    its own SIGTERM replaces the test's."""
    if os.path.exists("/etc/twcmanager/config.json"):
        pytest.skip("/etc/twcmanager/config.json exists; cannot control config")

    cfg = _retarget(
        _load_config(os.path.join(REPO, "etc", "twcmanager", ".testconfig.json")),
        tmp_path,
    )
    # Avoid a 10 s connect timeout to a MySQL server that isn't there.
    cfg["logging"]["MySQL"]["enabled"] = False
    # Keep the run hermetic: no MQTT clients dialing 127.0.0.1:1883.
    for section in ("control", "sources", "status"):
        cfg[section]["MQTT"]["enabled"] = False
    # Or Enphase dialing 127.0.0.1:1080, which hangs where loopback drops it
    cfg["sources"]["Enphase"]["enabled"] = False
    if configure:
        configure(cfg)
    (tmp_path / "config.json").write_text(json.dumps(cfg))

    env = dict(os.environ)
    env.pop("PYTEST_CURRENT_TEST", None)
    lib = os.path.join(REPO, "lib")
    env["PYTHONPATH"] = lib + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )

    proc = subprocess.Popen(
        [sys.executable, "-c", prelude + BOOT],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    lines = []

    def reader():
        for line in proc.stdout:
            lines.append(line)

    t = threading.Thread(target=reader, daemon=True)
    t.start()

    def output():
        return "".join(lines)

    try:
        deadline = time.time() + 60
        while time.time() < deadline:
            if "Starting main event loop" in output():
                break
            if proc.poll() is not None:
                break
            time.sleep(0.1)
        if "Starting main event loop" not in output():
            proc.kill()
            pytest.fail("main loop never started; output:\n" + output())
        time.sleep(settle)

        if not prelude:
            proc.send_signal(sig)
        try:
            rc = proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            t.join(5)
            pytest.fail("shutdown hung after SIGTERM; output:\n" + output())
        t.join(5)
        return rc, output()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_sigterm_exits_promptly_despite_non_daemon_thread(tmp_path, sig):
    rc, out = _runThenSigterm(tmp_path, sig=sig)
    assert rc == 0, "exit code %r; output:\n%s" % (rc, out)
    assert "Exiting after background tasks complete" in out, out
    assert "Shutdown complete" in out, out


def test_an_install_with_no_interface_runs_and_shuts_down_cleanly(tmp_path):
    # Gen3-only and vehicle-only installs load no interface module
    def noInterface(cfg):
        for name in ("Dummy", "RS485", "TCP"):
            cfg["interface"].setdefault(name, {})["enabled"] = False

    rc, out = _runThenSigterm(tmp_path, noInterface, settle=3.0)
    assert rc == 0, "exit code %r; output:\n%s" % (rc, out)
    assert "Traceback" not in out and "Unhandled Exception" not in out, out
    assert "Shutdown complete" in out, out


def test_an_absent_gen2_adapter_does_not_stop_startup(tmp_path):
    # Gen3-only and vehicle-only installs leave the Gen2 link enabled
    port = str(tmp_path / "ttyUSB0")

    def noAdapter(cfg):
        cfg["interface"]["Dummy"]["enabled"] = False
        cfg["interface"]["RS485"].update(enabled=True, port=port)

    rc, out = _runThenSigterm(tmp_path, noAdapter, settle=3.0)
    assert rc == 0, "exit code %r; output:\n%s" % (rc, out)
    assert out.count("No Gen2 TWCs can be controlled") == 1 and port in out, out
    assert "Traceback" not in out and "Unhandled Exception" not in out, out
    assert "Shutdown complete" in out, out


def test_a_wall_clock_step_is_not_reported_as_a_stall(tmp_path, monkeypatch):
    def noNetwork(cfg):
        cfg["logging"]["Sentry"]["enabled"] = False
        cfg["sources"]["Enphase"]["enabled"] = False

    monkeypatch.setattr(sys.modules[__name__], "BOOT", CLOCK_STEP + BOOT)
    rc, out = _runThenSigterm(tmp_path, noNetwork, settle=1.0)
    assert rc == 0 and "Linkready2" in out, out
    # A loaded test machine can stall for real, but not for 1000 s
    assert not re.search(r"stalled for 1\d{3}", out), out


@pytest.mark.parametrize(
    "trigger,swallow",
    [
        # Before the main loop's first iteration
        ("Starting main event loop", False),
        # Inside the loop, in a hook that drops every exception
        ("Linkready1", True),
    ],
)
def test_sigterm_while_logging_still_shuts_down(tmp_path, trigger, swallow):
    prelude = "TRIGGER = %r\nSWALLOW = %r\n" % (trigger, swallow)
    rc, out = _runThenSigterm(tmp_path, prelude=prelude + SIGTERM_WHILE_LOGGING)
    assert rc == 0, "exit code %r; output:\n%s" % (rc, out)
    assert "Shutdown complete" in out, out


@pytest.mark.parametrize("step", [-1000, 1000])
def test_heartbeats_go_on_after_a_wall_clock_step(tmp_path, monkeypatch, step):
    def logFrames(cfg):
        cfg["config"]["logLevel"] = 12  # INFO9: the frames sent

    prelude = "STEP = %d\n" % step + CLOCK_STEP_MID_MESSAGE
    monkeypatch.setattr(sys.modules[__name__], "BOOT", prelude + BOOT)
    rc, out = _runThenSigterm(tmp_path, logFrames, settle=7.0)
    assert rc == 0 and "CLOCK STEPPED" in out, out
    # FB E0 starts a master heartbeat
    assert "Tx@: FB E0" in out.split("CLOCK STEPPED")[1], out
    assert "We haven't heard from slave" not in out, out


@pytest.mark.parametrize(
    "deadline, drainUntil",
    [(1080.0, 1060.0), (1050.0, 1030.0), (1200.0, 1060.0)],
)
def test_vehicle_drains_leave_twenty_seconds_for_settings(deadline, drainUntil):
    # 60 s at most for the vehicle drain, and 20 s always left for
    # saveSettings. TWCManager.py runs at import: the helper is compiled
    # from its source
    import ast

    path = os.path.join(REPO, "lib", "TWCManager", "TWCManager.py")
    with open(path) as f:
        source = f.read()
    fn = next(
        n
        for n in ast.parse(source).body
        if isinstance(n, ast.FunctionDef) and n.name == "shutdownTimeouts"
    )
    ns = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), path, "exec"), ns)
    assert ns["shutdownTimeouts"](1000.0, deadline) == drainUntil
