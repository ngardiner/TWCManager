# setScheduledChargingSettings API Command

## Introduction

You can save the scheduled settings via a POST request. It sets the same
schedule as the Schedule page; see [Charge Scheduling](../../Scheduling.md).

## Format of request

The setScheduledChargingSettings API command should be accompanied by a JSON-formatted request payload, providing the data to set:

| Attribute            | Description |
| ---------------      | ------------------------------ |
| **enabled**          | `false` turns the schedule off. |
| **startingMinute**   | Minutes from midnight when the window opens. |
| **endingMinute**     | Minutes from midnight when the window closes. Less than `startingMinute` runs overnight. |
| **monday** … **sunday** | `true` for each day on which the window opens. |
| **amps**             | The most current, in amps, that scheduled cars share. |
| **timing**           | `start` charges from the start of the window. `late` finishes by the end of the window, starting each car as late as possible. Default `start`; any other value is refused with 400. |
| **flexStartEnabled** | `true` is the same as `timing` `late`; ignored when `timing` is given. |
| **flexBatterySize**  | Usable pack size in kWh that `late` plans a car with until it has learned that car's pack from its charging. Default 100, the largest pack, so every car finishes in time; set your car's to start closer to the end of the window. Must be more than 40. |

If `enabled` is false, no day is set, or a time or `amps` is missing, the
schedule is turned off.

A request with a value out of range, such as `amps` above
`wiringMaxAmpsAllTWCs`, is answered with HTTP 400 and changes nothing.

```
{
	"enabled": true,
	"startingMinute": 1260,
	"endingMinute": 420,
	"monday": true,
	"tuesday": true,
	"wednesday": true,
	"thursday": true,
	"friday": false,
	"saturday": false,
	"sunday": true,
	"amps": 20,
	"timing": "late",
	"flexBatterySize": 75
}
```

This charges each car to its limit by 07:00 on the nights from Sunday to
Thursday, starting it as late as it can and still finish.

An example of how to call this function via cURL is:

```
curl -X POST -d '{
	"enabled": true,
	"startingMinute": 1260,
	"endingMinute": 420,
	"monday": true,
	"tuesday": true,
	"wednesday": true,
	"thursday": true,
	"friday": false,
	"saturday": false,
	"sunday": true,
	"amps": 20,
	"timing": "late",
	"flexBatterySize": 75
}' http://192.168.1.1:8080/api/setScheduledChargingSettings
```
