# File Logging

## Introduction

The File logging module the debug information and statistical information which are printed to the console on a regular basis to a set of Log files in a directory specified in the configuration file.

This module is disabled by default. You might want this module enabled in your environment so you can log real-time status updates as vehicles charge, retaining that information locally.

A new file will be created every hour. The files are deleted after 24 hours.

Use this logging with care, it can break you SD card.

## Configuration Options

The following options exist for this Logging module:

| Option  | Example  | Description |
| ------- | -------- | ----------- |
| enabled | *false*  | Boolean value determining if the logging module should be activated. The default is *false*. |
| path    | */etc/twcmanager/log* | *required* A path to create the log files under. Make sure you make this path writable to the user that TWCManager runs as. |

### Example Configuration

Below is an example configuration for this module.

```
"logging":{
   "FileLogger": {
      "enabled": true,
      "path": "/etc/twcmanager/log"
   },
```
