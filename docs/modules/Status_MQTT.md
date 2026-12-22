# MQTT Status Module

## Introduction

The MQTT Status Module provides a mechanism to publish MQTT topic values to an MQTT broker.

The module uses supplied credentials to connect to the MQTT server, and publishes status updates. The name of the MQTT topics used are prefixed with a specified prefix, which is configured as TWC by default in the configuration file.

## MQTT Topics

| MQTT Topic                       | Value                                  | Example |
| -------------------------------- | -------------------------------------- | ------- |
| *prefix*/all/maxAmpsForSlaves    | Integer: Total number of amps on power circuit to divide amongst Slave TWCs | 32 |
| *prefix*/all/totalAmpsInUse      | Float: Amps in use across all slaves   | 16.24 |
| *prefix*/*charger*/ampsInUse     | Float: Amps in use for given Slave TWC | 8.52 |
| *prefix*/*charger*/ampsMax       | Integer: Reported maximum amperage per Slave TWC | 32 |
| *prefix*/*charger*/carsCharging  | Boolean: Will be 0 if Slave TWC does not have a connected charging vehicle, or 1 if it does. |
| *prefix*/*charger*/currentVehicleVIN | String: The VIN of a vehicle currently charging from this Slave TWC. |
| *prefix*/*charger*/lastVehicleVIN | String: The VIN of the vehicle previously charging from this Slave TWC. |
| *prefix*/*charger*/lifetimekWh   | Integer: Lifetime kWh output by specified charger. | 159 |
| *prefix*/*charger*/power         | Float: Actual amps being consumed as reported by the Slave TWC. | 14.51 |
| *prefix*/*charger*/state         | Integer: State code reported by TWC. Please see table below for state codes. |
| *prefix*/*charger*/voltagePhase*X* | Integer: Volts per phase (a/b/c) per Slave TWC  | 243 |
| *prefix*/config/chargeNowAmps    | Integer: Amps requested by Charge Now, or 0 when Charge Now is not running | 16 |
| *prefix*/config/minAmpsPerTWC    | Integer: Minimum amps to charge per TWC (from config) | 6 |
| *prefix*/config/nonScheduledAction | Integer: What to do outside scheduled charging: 1 (charge at the non-scheduled rate), 2 (do not charge) or 3 (track green energy) | 1 |
| *prefix*/config/nonScheduledAmpsMax | Integer: Non-scheduled charge rate, in amps for all TWCs together | 24 |

### Current settings

`chargeNowAmps`, `nonScheduledAction` and `nonScheduledAmpsMax` are the settings that the [MQTT Control module](Control_MQTT.md) can change. They show the current value wherever it was set: MQTT, the web interface or the HTTP API. A change is published the next time the charging policy is evaluated. That is at once for a change made with MQTT, or with Charge Now, and within `policyCheckInterval` (30 seconds by default) for other changes. After TWCManager starts or reconnects to the broker, all three are published within the same interval.

They are published only when TWCManager runs as a master (`fakeMaster` is 1).

### HomeAssistant Discovery
By default, Home Assistant automatic discovery is disabled. To enable it, add the following MQTT Status configuration:
```
"status": {
  "MQTT": {
    "homeassistantDiscovery": true,
    "discoveryPrefix": "homeassistant",
    "deviceNamePrefix": "TWC"
  }
}
```
This will allow Home Assistant to automatically discover the published MQTT sensors.

### Rate limiting

By default, the MQTT Status Module will limit one update per topic per 60 seconds. The reason for this is that MQTT publishing is an asynchronous process. Updates are queued and sent in order to the MQTT broker. If there was a delay in publishing and acknowledging the MQTT messages on the broker side, the queue would continue to grow and the message buffer would consume more memory until it eventually ran out of available memory.

Topics under *prefix*/config are not rate limited. They change rarely, and are published when their value changes.

This isn't going to be an issue in all environments, but defaulting to a configuration that cannot effectively handle latency would be a worse situation. If you'd like to reduce or even disable the rate limiting, you can adjust it in the configuration file:

```
"status": {
  "MQTT": {
    "ratelimit": {number in seconds for how many seconds per update per topic, or 0 to disable)
  }
}
```

### State Codes

The following state codes are reported by Slave TWCs:

| State Code | Description |
| ---------- | ----------- |
| 0          | Ready. Car may or may not be plugged in to TWC |
| 1          | Plugged in and charging                        |
| 2          | Error                                          |
| 3          | Plugged in, do not charge (vehicle finished charging or error) |
| 4          | Plugged in, ready to charge or charge is scheduled |
| 5          | Busy                                               |
| 6          | TBA. Version 2 only.  |
| 7          | TBA. Version 2 only.  |
| 8          | Starting to charge.                                |
| 9          | TBA. Version 2 only.  |
| 10         | Amp adjustment period complete. |
| 15         | Unknown.              |

