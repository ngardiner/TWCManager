# setSetting API Command

## Introduction

The setSetting API command provides an interface to directly specify TWCManager settings via the HTTP API.

It sets the settings the Settings and Schedule pages control, such as `nonScheduledAmpsMax`, `nonScheduledAction` or `homeLat`, to a value those pages could set: a rate up to `wiringMaxAmpsAllTWCs`, an hour from 0 to 23, a latitude from -90 to 90. Any other setting, or a value out of range, is answered with HTTP 400 and an `error` saying why, and nothing changes. Where a dedicated API command exists, prefer it.

## Format of request

The setSetting command can manipulate one setting at a time. The request consists of two values, setting and value.

The following example shows how you could manipulate the Home Latitude value via the API.

```
{
  "setting": "homeLat",
  "value": 47.6
}
```

An example of how to call this function via cURL is:

```
curl -X POST -d '{ "setting": "homeLat", "value": 47.6 }' http://192.168.1.1:8080/api/setSetting
```
