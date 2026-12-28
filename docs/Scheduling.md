# Charge Scheduling

The Schedule page sets one charging window that repeats on the days you pick.

## Setting a schedule

- **Scheduled Charge Rate**: the most current, in amps, that scheduled cars
  share. Choose "Disabled" to turn the schedule off.
- **Scheduled Charge Time**: when the window opens and closes, in 15-minute
  steps. A window that closes earlier in the day than it opens runs overnight.
- **Days**: tick the days on which the window opens. A window from 22:00 to
  06:00 ticked on Monday runs from Monday night into Tuesday morning.
- **Timing**: how cars use the window (below).
- **Resume tracking green energy at**: Track Green Energy does not start before
  this time each day.

Outside the window, the Non-Scheduled Charging action on the Settings page
applies.

## Timing

**Charge from the start of the window** charges every plugged-in car at the
scheduled rate from the moment the window opens until it closes.

**Finish by the end of the window, starting as late as possible** works out how
long each car needs to reach its charge limit and starts it just in time to
finish when the window closes, so a battery sits full for as short a time as
possible.

- It works for every car TWCManager can identify, on any EVSE it manages. A
  car it cannot identify is not planned, and follows the Non-Scheduled
  Charging action.
- Cars sharing a circuit are planned together, so each starts early enough to
  finish while sharing it.
- A car with no battery reading is assumed to be empty, so it starts early
  rather than finishing late.
- A car whose own charger is slower than its EVSE is planned at its own rate,
  once the Tesla API or BLE has read it charging on an EVSE that offered more
  than it could take. TWCManager remembers that rate across restarts.
- A car slows its own charging above 92%, sooner on a faster circuit, and its
  last point takes up to an hour, so a target above 92% gets extra time. Once
  a car is charging toward its target, the plan uses the car's own time to
  full instead (on Fleet Telemetry, when the config includes
  `TimeToFullCharge`).
- If you set a grid limit (`maxAmpsAllowedFromGrid`), the start is planned
  against the house's own draw at the same time on each of the last two days,
  so a brief spike in the house's load doesn't start a car early. With the
  Powerwall 2 EMS module, a battery that charges from the grid at the same time
  each night counts as part of that draw. This needs an EMS module reporting consumption, and a day of
  history to take effect; changing the limit takes effect at once.
- The target is the Scheduled Charging policy's charge limit if it sets one
  from 50 to 100: `scheduledLimit`, or the `charge_limit` of a Scheduled
  Charging policy you override (see
  [Policy Customization](PolicyCustomization.md)). Otherwise it is the car's
  own limit.
- Until a car's start, the Non-Scheduled Charging action applies to it, as
  outside the window.
- Once a car starts, it charges at the rate it needs to finish on time and
  keeps charging until it reaches its target or the window closes.
- Emergency policies and Charge Now pause the plan while they apply. See
  [Policy Customization](PolicyCustomization.md#planned-charges).

### Pack size

A car on Fleet Telemetry whose telemetry config includes
`NominalFullPackEnergyKwh` is planned with the pack size it reports. Otherwise,
TWCManager learns each car's pack size once the car has charged about 10% of
its battery in one session, for cars it reads through the Tesla API, BLE or
TeslaMate. Until then, and for other cars read only through Fleet Telemetry, the
start time is worked out from a pack size of 100 kWh unless you set one. A
100 kWh pack is the largest TWCManager expects, so a smaller car starts earlier
than it needs to and finishes ahead of time. To start a new car closer to the
deadline before its pack is learned, set its usable pack size with the
`flexBatterySize` parameter of the
[setScheduledChargingSettings](modules/control_HTTP_API/setScheduledChargingSettings.md)
API command.

## Home automation

The same settings can be made with the
[setScheduledChargingSettings](modules/control_HTTP_API/setScheduledChargingSettings.md)
API command.
