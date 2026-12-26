# MQTT Control Module

## Introduction

The MQTT Control Module allows control over the TWCManager Tesla Wall Charger controller using MQTT topics. By publishing commands via MQTT, the behaviour of the charger (such as charger timing and mode) can be controlled.

### Status

| Detail          | Value          |
| --------------- | -------------- |
| **Module Name** | MQTTControl    |
| **Module Type** | Status         |
| **Status**      | In Development |

## Configuration

The following table shows the available configuration parameters for the MQTT Control module.

| Parameter   | Value         |
| ----------- | ------------- |
| enabled     | *required* Boolean value, ```true``` or ```false```. Determines whether we will enable MQTT control. |
| brokerIP    | *required* The IP address of the MQTT broker. We subscribe to control topics under this MQTT broker. |
| brokerPort  | *optional* The port of the MQTT broker. Defaults to 1883, or 8883 for TLS. |
| brokerTLS   | *optional* Set to true to use SSL/TLS encrpytion, defaults to false. |
| topicPrefix | *required* MQTT topic prefix for control topics. |
| username    | *optional* Username for connecting to MQTT server (if authentication is required). |
| password    | *optional* Password for connecting to MQTT broker (if authentication is required). |

### JSON Configuration Example

```
"control": {
  "MQTT": {
    "enabled": true,
    "brokerIP": "192.168.1.2",
    "topicPrefix": "TWC",
    "username": "mqttuser",
    "password": "mqttpass"
  }
}
```

## MQTT Topics

TWCManager subscribes to everything under the topic prefix and acts on the topics below. Publish the payload as plain text. A payload that is not in the format shown, or is outside the range given, is logged and ignored; nothing changes.

| MQTT Topic                                | Value | Description |
| ----------------------------------------- | ----- | ----------- |
| *prefix*/control/chargeNow                | AA,SS | Starts charging at AA amps for SS seconds immediately. e.g. `8,3600` = 8 Amps for 1 hour. AA is a whole number from 1 up to `wiringMaxAmpsAllTWCs`; SS is a whole number of seconds, 0 or more. |
| *prefix*/control/chargeNowEnd             | None | Stops immediate charging. |
| *prefix*/control/nonScheduledAmpsMax      | AA | Sets the rate, in amps, that the EVSE charges at outside any scheduled charging time when the Non-Scheduled action is fixed rate. AA is a whole number from 0 to `wiringMaxAmpsAllTWCs`; `0` charges no power. The setting is saved, so it survives a restart. |
| *prefix*/control/nonScheduledAction       | N | Sets what the EVSE does outside any scheduled charging time: `1` charges at a fixed rate (the `nonScheduledAmpsMax` rate), `2` does not charge, `3` tracks green energy. Any other value is ignored. The setting is saved, so it survives a restart. |
| *prefix*/control/stop                     | None | Stops TWCManager. |

The same two Non-Scheduled settings appear on the Settings page of the web interface.

Choosing `2` (do not charge) sets the fixed rate to 0. Switching back to `1` does not restore the old rate, so publish the rate you want to `nonScheduledAmpsMax` again.
