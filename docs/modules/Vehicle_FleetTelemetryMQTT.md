# Tesla Fleet Telemetry Vehicle Integration via MQTT

## Introduction

Tesla <a href="https://developer.tesla.com/docs/fleet-api/fleet-telemetry">Fleet Telemetry</a> is the Tesla preferred way of receiving data from vehicles. It replaces polling the `vehicle_data` API endpoint for all Tesla's except pre-2021 Model S and X cars. It is faster and a lot <a href="https://developer.tesla.com">cheaper</a> than using the API.

The purpose of this integration is to allow users of TWCManager to receive real-time status data from their cars without constantly polling the Tesla Fleet API. While TWCManager is connected to the MQTT broker and the broker's telemetry feed is healthy, the car's data comes from telemetry, and a sleeping car does not cause TWCManager to poll `vehicle_data`. TWCManager falls back to polling the API only when the broker or the telemetry server is down, and telemetry takes over again once it is restored.

## Requirements

You need to set up a Tesla Fleet Telemetry server with the MQTT data store configured. TWCManager will pick up the data from MQTT server. There are many guides on how to this but simply following the <a href="https://developer.tesla.com/docs/fleet-api/fleet-telemetry">instructions</a> from Tesla should work. These start with setting up a <a href="https://github.com/teslamotors/vehicle-command">vehicle-command</a> HTTP proxy. You need to do this only once. Once the key is paired with you vehicles you can reuse it to configure the fleet-telemetry config as well.

When the vehicle-command HTTP proxy is working, configure the appropriate settings in the TWCManager `config.json`:

```
        "teslaApiClientID": "client-id-of-registered-app",
        "teslaProxy": "https://localhost:4443",
        "teslaProxyCert": "/path/to/public_key.pem",
```

## Integrations

### Tesla Fleet Telemetry

The Tesla Fleet Telemetry server reference implementation comes with various data stores. Since TWCManager already uses MQTT for various integrations, using the MQTT data store was easy to implement.

#### Docker Configuration

In addition to the `docker-compose.json` method documented by Tesla a simple `docker create` or `docker run` command can be used to run the Tesla Fleet Telemetry server with the docker image from <a href="https://hub.docker.com/r/tesla/fleet-telemetry">tesla/fleet-telemetry</a> :

```
docker create \
  --name fleet-telemetry \
  --restart always \
  -p 4433:4433 \
  -v /etc/fleet-telemetry:/etc/fleet-telemetry \
  tesla/fleet-telemetry
```

#### Fleet Telemetry Server Configuration

Below is a working example configuration to place in `/etc/fleet-telemetry/config.json`

Some notes:

* Using a self-signed CA works just fine. Check out <a href="https://easy-rsa.readthedocs.io/en/latest/">easy-rsa</a> for a simple way to achieve this. Just make sure the CN of your server certificate matches the `hostname` in the `config.json`.
* You can run the server on any TCP port you like
* If your Telsa connects to your local Wifi network at home, it can stream the telemetry data directly to a server in your local network
* If you want to use the fleet telemetry during drivers, make sure the telemetry server TCP port is reachable from the public internet
* The MQTT setting `retained` is used so TWCManager can see which vehicles are sending telemetry data even if they are currently asleep 
* The `connectivity` record is required: it is the only signal that a car is online or offline (`CONNECTED` and `DISCONNECTED`). `Gear` and `DetailedChargeState` only refine it, so without `connectivity` in `records` TWCManager cannot tell when the car goes offline.
* The Tesla Fleet Telemetry server reference implementation is secured with client TLS certificates. This means only Tesla cars can connect to it. Random internet bots probing your server IP and port will not get past this protection.


```
{
  "host": "0.0.0.0",
  "hostname": "telemetry.example.com",
  "port": 4433,
  "log_level": "info",
  "json_log_enable": true,
  "namespace": "tesla_telemetry",
  "reliable_ack": false,
  "monitoring": {
    "prometheus_metrics_port": 9090,
    "profiler_port": 4269,
    "profiling_path": "/tmp/trace.out"
  },
  "rate_limit": {
    "enabled": true,
    "message_interval_time": 30,
    "message_limit": 1000
  },
  "tls": {
    "server_cert": "/etc/fleet-telemetry/selfsigned-cert.pem",
    "server_key": "/etc/fleet-telemetry/selfsigned-key.pem"
  },
  "mqtt": {
    "broker": "192.168.1.2:1883",
    "client_id": "fleet-telemetry",
    "username": "mqttuser",
    "password": "mqttuser",
    "topic_base": "telemetry",
    "qos": 1,
    "retained": true,
    "connect_timeout_ms": 10000,
    "publish_timeout_ms": 2500,
    "disconnect_timeout_ms": 250,
    "connect_retry_interval_ms": 10000,
    "keep_alive_seconds": 30
  },
  "records": {
    "alerts": [
      "mqtt",
      "logger"
    ],
    "errors": [
      "mqtt",
      "logger"
    ],
    "V": [
      "mqtt",
      "logger"
    ],
    "connectivity": [
      "mqtt",
      "logger"
    ]
  }
}
```

#### Fleet Telemetry Server Registraton
Once your Telsa Fleet Telemetry Server is running you need to register it with your car(s). You need a working Tesla vehicle-command HTTP proxy for this. 

TWCManager does not require many data points to function. All data is only sent to the telemetry server when it changes but never more often than the configured `interval_seconds`. You can add more <a href="https://developer.tesla.com/docs/fleet-api/fleet-telemetry/available-data">available data</a> from your car if you need it for other purposes.

The `minimum_delta` values (ChargerVoltage 50, ChargeAmps 1, ChargeCurrentRequest 1, ACChargingPower 0.5, BatteryLevel 1, Location 30 metres) mean the car does not report changes finer than TWCManager uses, which sends fewer messages without losing anything that presence or rating uses. `minimum_delta` applies to numeric fields only and needs firmware 2024.44.32 or later. Cars always send typed values (numbers, booleans, prefixed enum names), so `prefer_typed` is always on.

Tesla charges $1 for every 150,000 values the car sends, taken from the same $10 monthly credit as commands and wakes. While the feed is down, the vehicle watch covers the car (see Vehicle watch in [Settings](../Settings.md)).

Fleet Telemetry is recommended for a car on the Fleet API with no Bluetooth (TeslaBLE) connection, as the cheaper option. Without it, the vehicle watch still sees such a car arrive, leave, plug in and charge, using the free online check and a paid `vehicle_data` read when the car wakes (about $0.01 a day for a car with a few trips).

Save the config below to `fleet-telemetry-config.json`

* Replace `TESLA_VIN1` and `TESLA_VIN2` with the VIN(s) of your car(s)
* Replace `hostname` with the hostname of your server (should be resolvable in DNS!)
* Replace `port` with the TCP port where your server is reachable either inside your local network or on the internet (or preferably both)
* Replace the certificate in `"ca"` with the certificate of the CA you used. Either self-signed or commercial.

```
{
    "vins": [
        "TESLA_VIN1",
        "TESLA_VIN2"
    ],
    "config": {
        "hostname": "telemetry.example.com",
        "port": 4433,
        "ca": "-----BEGIN CERTIFICATE-----\nMIICETCCAZegAwIBAgIUV6uzlujiD32rb9vQO9jMvk6JWiIwCgYIKoZIzj0EAwIw\nHTEbMBkGA1UEAwwSTW91bnQgS25vd2xlZGdlIENBMB4XDTI1MDMwMTE2MzUyMFoX\nDTQ1MDIyNDE2MzUyMFowHTEbMBkGA1UEAwwSTW91bnQgS25vd2xlZGdlIENBMHYw\nEAYHKoZIzj0CAQYFK4EEACIDYgAEEfUrjGY1irTQfhw4pOINzOiBSaKoGZwFGo+M\nLK7qQNj1jp3dbx65tS53CtIqjDVL+Gmt9EqLAoSnzxtUGjiZi7uFgLfeUOzeP3vX\n4DxeIezfDLgU0NH4KJcDhnZM9ln6o4GXMIGUMAwGA1UdEwQFMAMBAf8wHQYDVR0O\nBBYEFBzwtrkUd6cnUaa+QMs1DHyvW1qbMFgGA1UdIwRRME+AFBzwtrkUd6cnUaa+\nQMs1DHyvW1qboSGkHzAdMRswGQYDVQQDDBJNb3VudCBLbm93bGVkZ2UgQ0GCFFer\ns5bo4g99q2/b0DvYzL5OiVoiMAsGA1UdDwQEAwIBBjAKBggqhkjOPQQDAgNoADBl\nAjEAyblL768SxxDqkNpGKHdn6aO+idhV/3j+eYdktJRJ2avqOT3rbwY8zjj5lXuv\nfFN1AjBnvcQBzIiUG5rLd4itSKl4FQkHMbCkOUNbqBlu8aT9YusMeMsfTq63KSc5\ns142lUE=\n-----END CERTIFICATE-----",
        "fields": {
            "Location": {
                "interval_seconds": 60,
                "minimum_delta": 30
            },
            "Gear": {
                "interval_seconds": 60
            },
            "DetailedChargeState": {
                "interval_seconds": 60
            },
            "ChargeAmps": {
                "interval_seconds": 60,
                "minimum_delta": 1
            },
            "ChargerVoltage": {
                "interval_seconds": 60,
                "minimum_delta": 50
            },
            "ChargerPhases": {
                "interval_seconds": 60
            },
            "ChargeCurrentRequest": {
                "interval_seconds": 60,
                "minimum_delta": 1
            },
            "FastChargerPresent": {
                "interval_seconds": 60
            },
            "FastChargerType": {
                "interval_seconds": 60
            },
            "ChargingCableType": {
                "interval_seconds": 60
            },
            "ACChargingPower": {
                "interval_seconds": 60,
                "minimum_delta": 0.5
            },
            "ChargeCurrentRequestMax": {
                "interval_seconds": 60
            },
            "BatteryLevel": {
                "interval_seconds": 60,
                "minimum_delta": 1
            },
            "ChargeLimitSoc": {
                "interval_seconds": 60
            },
            "TimeToFullCharge": {
                "interval_seconds": 60
            },
            "VehicleName": {
                "interval_seconds": 60
            },
            "NominalFullPackEnergyKwh": {
                "interval_seconds": 3600
            }
        }
    }
}
```

The fields fall into five groups:

* Presence (`Location`, `Gear`, `DetailedChargeState`; with the `connectivity` record) tells TWCManager whether the car is home, parked and plugged in.
* Charging (`ChargeAmps`, `ChargerVoltage`, `ChargerPhases`, `ChargeCurrentRequest`) gives the current, voltage and phases. Without them a car on a mobile connector has no amps, voltage or phases, and TWCManager cannot see that it is drawing current.
* Home-charger narrowing (`FastChargerPresent`, `FastChargerType`, `ChargingCableType`, `ACChargingPower`, `ChargeCurrentRequestMax`) lets TWCManager tell a plug-in at a fast charger near home from one at a home charger.
* Display (`BatteryLevel`, `ChargeLimitSoc`, `VehicleName`) is what the web interface shows. `VehicleName` also maps the car to its VIN.
* Planning (`NominalFullPackEnergyKwh`, `TimeToFullCharge`) is the pack size flex start plans with, and the car's own time to full once it is charging; the web interface also shows the time. To get them on a car already streaming, add them to the config and send the config again. For a car that does not send its pack size, it comes from the other sources in [Scheduling](../Scheduling.md#pack-size).

With a Fleet API token, TWCManager reads each car's telemetry config (`GET fleet_telemetry_config`, a free call that does not wake the car) a few minutes after startup and once a day. It logs a warning, and shows it on the car's Vehicle Details page, if the car has no config, has not applied it yet, or lacks a required field. The check covers every car on the Fleet API account, so a car you do not stream (one too old for Fleet Telemetry, or one you never configured) gets this warning too, once each time TWCManager starts; that is expected. The required fields are `Location`, `Gear`, `DetailedChargeState`, `ChargeAmps`, `ChargerVoltage`, `ChargerPhases`, `ChargeCurrentRequest`, `BatteryLevel` and `ChargeLimitSoc`; the home-charger narrowing fields, `TimeToFullCharge`, `VehicleName` and `NominalFullPackEnergyKwh` are optional.

Send this configration to the VINs inside it using the <a href="https://developer.tesla.com/docs/fleet-api/endpoints/vehicle-endpoints#fleet-telemetry-config-create">fleet_telemetry_config</a> API endpoint.

Example command:

```
curl -s -o out.json --cacert proxy.crt --header "Authorization: Bearer $TESLA_AUTH_TOKEN" -H 'Content-Type: application/json' --data @fleet-telemetry-config.json https://localhost:4443/api/1/vehicles/fleet_telemetry_config
```

#### What it costs

Tesla bills Fleet Telemetry by the signal (each field the car streams). The Vehicles page shows an approximate cost for this month, in total and for each car, and each car's page counts its signals by field. The count is what TWCManager received; Tesla bills what the car sent, which also includes anything sent while TWCManager was not running and fields it does not subscribe to, so the bill can be higher. If one field drives most of the count, a coarser `minimum_delta` for it in your telemetry configuration cuts the cost.

#### TWCManager Configuration

```
   "vehicle": {
        "teslaFleetTelemetryMQTT": {
          "enabled": true,
          "syncTelemetry": true,
          "mqtt_host": "192.168.1.1",
          "mqtt_user": "mqttuser",
          "mqtt_pass": "mqttpass",
          "mqtt_prefix": "telemetry"
        },
```