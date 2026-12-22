"""
The settings that MQTT can control are published as status topics, so a client
sees their current values and the changes that other interfaces make.
"""

from unittest.mock import Mock, patch

import pytest

from TWCManager.Policy.Policy import Policy
from TWCManager.Status.MQTTStatus import MQTTStatus
from TWCManager.TWCMaster import TWCMaster

NOW = 1_700_000_000.0


@pytest.fixture
def wired(tmp_path):
    """A real master, policy and MQTT status module; only the client is fake."""
    config = {
        "config": {
            "settingsPath": str(tmp_path),
            "wiringMaxAmpsAllTWCs": 80,
            "wiringMaxAmpsPerTWC": 80,
            "minAmpsPerTWC": 6,
        },
        "status": {
            "MQTT": {"enabled": True, "brokerIP": "192.0.2.1", "topicPrefix": "TWC"}
        },
    }
    master = TWCMaster("AB", config)
    master.queue_background_task = Mock()
    with patch.object(MQTTStatus, "_init_mqtt_client"):
        status = MQTTStatus(master)
    status.client = Mock()
    status.client.publish.return_value.rc = MQTTStatus.mqtt.MQTT_ERR_SUCCESS
    status.mqttConnected(None, None, None, 0)
    master.registerModule({"name": "MQTTStatus", "ref": status, "type": "Status"})
    policy = Policy(master)
    master.registerModule({"name": "Policy", "ref": policy, "type": "Policy"})
    with patch("time.time", return_value=NOW):
        yield master, policy, status


def published(status):
    """The settings topics sent since the last call."""
    names = ("nonScheduledAmpsMax", "nonScheduledAction", "chargeNowAmps")
    sent = [
        (c.args[0], str(c.kwargs["payload"]))
        for c in status.client.publish.call_args_list
        if c.args[0].endswith(names)
    ]
    status.client.publish.reset_mock()
    return sent


@pytest.mark.parametrize(
    "ends,chargeNow",
    [(NOW + 1, "16"), (NOW - 1, "0"), (0, "0")],
    ids=["running", "expired", "never set"],
)
def test_policy_pass_publishes_the_controllable_settings(wired, ends, chargeNow):
    master, policy, status = wired
    master.settings.update(
        nonScheduledAmpsMax="24",  # the web settings form stores strings
        nonScheduledAction=1,
        chargeNowAmps=16,
        chargeNowTimeEnd=ends,
    )
    policy.setChargingPerPolicy()
    assert sorted(published(status)) == [
        ("TWC/config/chargeNowAmps", chargeNow),
        ("TWC/config/nonScheduledAction", "1"),
        ("TWC/config/nonScheduledAmpsMax", "24"),
    ]


def test_only_a_changed_setting_is_sent_again_and_without_waiting(wired):
    master, policy, status = wired
    master.settings["nonScheduledAmpsMax"] = 24
    policy.setChargingPerPolicy()
    published(status)
    master.settings["nonScheduledAmpsMax"] = 0
    # Same clock reading: well inside the 60 s rate limit
    policy.setChargingPerPolicy()
    assert published(status) == [("TWC/config/nonScheduledAmpsMax", "0")]


def test_settings_missed_while_disconnected_are_sent_after_connecting(wired):
    master, policy, status = wired
    policy.setChargingPerPolicy()
    published(status)
    status.mqttDisconnected(None, None, 0)
    master.settings["nonScheduledAmpsMax"] = 10
    policy.setChargingPerPolicy()
    assert published(status) == []
    # A broker that restarted may have lost the retained values too
    status.mqttConnected(None, None, None, 0)
    policy.setChargingPerPolicy()
    assert sorted(published(status)) == [
        ("TWC/config/chargeNowAmps", "0"),
        ("TWC/config/nonScheduledAction", "1"),
        ("TWC/config/nonScheduledAmpsMax", "10"),
    ]
