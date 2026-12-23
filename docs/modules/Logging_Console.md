# Console Logging

## Introduction

The console logging module replaces existing functionality which was included in the TWCManager daemon for printing status information to the console.

This module is enabled by default. You might want this module enabled in your environment so you can monitor real-time status updates as vehicles charge.

## Configuration Options

There are currently no specific configuration options for this module, other than enabling or disabling the module.

| Option  | Example | Description |
| ------- | ------- | ----------- |
| enabled | *true*  | Boolean value determining if the console logging module should be activated. The default is *true*. |

### Example Configuration

Below is an example configuration for this module.

```
"logging":{
    "Console": {
        "enabled": true
    }
```
