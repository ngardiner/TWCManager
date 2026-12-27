"""
Remote MQTT commands that change charging: each accepted command must land
in master settings, re-run policy and queue a settings save; anything out of
range or malformed must leave everything untouched.
"""

import queue
from unittest.mock import Mock, patch

import pytest

from TWCManager.Control.MQTTControl import MQTTControl
from TWCManager.TWCMaster import TWCMaster

NOW = 1000.0

# Settings before each command; every value differs from what any accepted
# row writes, so a dropped write shows up.
INITIAL = {
    "chargeNowAmps": 5,
    "chargeNowTimeEnd": 500,
    "nonScheduledAmpsMax": 10,
    "nonScheduledAction": 1,
}


class RecordingPolicy:
    def __init__(self):
        self.applied = 0

    def applyPolicyImmediately(self):
        self.applied += 1


def makeMaster(tmp_path, mqtt):
    cfg = {
        "config": {
            "settingsPath": str(tmp_path),
            "maxAmpsPerTWC": 32,
            "wiringMaxAmpsAllTWCs": 80,
        },
        "control": {"MQTT": mqtt},
    }
    master = TWCMaster("AB", cfg)
    # The task queue is class-level; give this master its own so saves
    # queued by other tests can't satisfy or block ours.
    master.backgroundTasksCmds = {}
    master.backgroundTasksQueue = queue.Queue()
    return master


@pytest.fixture
def wired(tmp_path):
    """A real master and the on_message handler MQTTControl gave the client."""
    master = makeMaster(
        tmp_path, {"enabled": True, "brokerIP": "192.0.2.1", "topicPrefix": "twc"}
    )
    policy = RecordingPolicy()
    master.modules["Policy"] = {"ref": policy}
    master.settings.update(INITIAL)
    mqtt = Mock()
    with patch.object(MQTTControl, "mqtt", mqtt):
        MQTTControl(master)
    onMessage = mqtt.Client.return_value.on_message
    return master, policy, onMessage


def send(onMessage, topic, payload):
    onMessage(None, None, Mock(topic=topic, payload=payload.encode("utf-8")))


@pytest.mark.parametrize(
    "topic, payload, changed",
    [
        (
            "twc/control/chargeNow",
            "24,3600",
            {"chargeNowAmps": 24, "chargeNowTimeEnd": 4600.0},
        ),
        (
            "twc/control/chargeNow",
            "32,60",
            {"chargeNowAmps": 32, "chargeNowTimeEnd": 1060.0},
        ),
        (
            "twc/control/chargeNow",
            "1,0",
            {"chargeNowAmps": 1, "chargeNowTimeEnd": 1000.0},
        ),
        # Charge Now amps are shared by all TWCs: wiringMaxAmpsAllTWCs is 80
        ("twc/control/chargeNow", "81,60", {}),
        ("twc/control/chargeNow", "0,60", {}),
        ("twc/control/chargeNow", "24,-1", {}),
        ("twc/control/chargeNow", "abc,60", {}),
        ("twc/control/chargeNow", "24", {}),
        ("twc/control/chargeNowEnd", "", {"chargeNowAmps": 0, "chargeNowTimeEnd": 0}),
        ("twc/control/nonScheduledAmpsMax", "0", {"nonScheduledAmpsMax": 0}),
        ("twc/control/nonScheduledAmpsMax", "80", {"nonScheduledAmpsMax": 80}),
        ("twc/control/nonScheduledAmpsMax", "81", {}),
        ("twc/control/nonScheduledAmpsMax", "-1", {}),
        ("twc/control/nonScheduledAmpsMax", "x", {}),
        # Do not Charge stops the car only with a non-scheduled rate of 0
        (
            "twc/control/nonScheduledAction",
            "2",
            {"nonScheduledAction": 2, "nonScheduledAmpsMax": 0},
        ),
        ("twc/control/nonScheduledAction", "3", {"nonScheduledAction": 3}),
        ("twc/control/nonScheduledAction", "0", {}),
        ("twc/control/nonScheduledAction", "4", {}),
        ("twc/control/nonScheduledAction", "x", {}),
        # Another installation's prefix must not control this one
        ("other/control/chargeNow", "24,3600", {}),
        ("twc/status/chargeNow", "24,3600", {}),
    ],
)
def test_command_applies_or_leaves_state_untouched(wired, topic, payload, changed):
    master, policy, onMessage = wired

    with patch("TWCManager.TWCMaster.time.time", return_value=NOW):
        send(onMessage, topic, payload)

    assert {k: master.settings[k] for k in INITIAL} == {**INITIAL, **changed}
    accepted = bool(changed)
    assert policy.applied == (1 if accepted else 0)
    assert ("saveSettings" in master.backgroundTasksCmds) == accepted


def test_stop_interrupts_main_thread(wired):
    _, _, onMessage = wired
    with patch.object(MQTTControl, "_thread") as thread:
        send(onMessage, "twc/control/stop", "")
    thread.interrupt_main.assert_called_once_with()


@pytest.mark.parametrize(
    "mqtt",
    [
        {"enabled": False, "brokerIP": "192.0.2.1"},
        {"enabled": True, "brokerIP": None},
        {},
    ],
)
def test_disabled_or_brokerless_config_releases_module(tmp_path, mqtt):
    master = makeMaster(tmp_path, mqtt)
    client = Mock()
    with patch.object(MQTTControl, "mqtt", client):
        MQTTControl(master)
    assert "MQTTControl" in master.releasedModules
    client.Client.assert_not_called()


class _RecordingMQTTClient:
    """Stands in for paho's Client, recording calls in order."""

    def __init__(self, *args, **kwargs):
        self.calls = []

    def username_pw_set(self, username, password):
        self.calls.append(("username_pw_set",))

    def tls_set(self, *args, **kwargs):
        self.calls.append(("tls_set",))

    def connect_async(self, host, port=1883, keepalive=60):
        self.calls.append(("connect_async", host, port))

    def loop_start(self):
        self.calls.append(("loop_start",))


@pytest.mark.parametrize(
    "brokerTLS, expected_calls",
    [
        (True, [("tls_set",), ("connect_async", "broker.local", 8883)]),
        (False, [("connect_async", "broker.local", 1883)]),
    ],
)
def test_broker_tls_setting_controls_encryption(monkeypatch, brokerTLS, expected_calls):
    from types import SimpleNamespace

    from TWCManager.Control.MQTTControl import MQTTControl

    master = SimpleNamespace(
        config={
            "control": {
                "MQTT": {
                    "enabled": True,
                    "brokerIP": "broker.local",
                    "topicPrefix": "twc",
                    "brokerTLS": brokerTLS,
                }
            }
        }
    )
    clients = []

    def make_client(*args, **kwargs):
        clients.append(_RecordingMQTTClient())
        return clients[-1]

    monkeypatch.setattr(MQTTControl.mqtt, "Client", make_client)
    MQTTControl(master)

    connect_calls = [c for c in clients[0].calls if c[0] != "loop_start"]
    assert connect_calls == expected_calls
