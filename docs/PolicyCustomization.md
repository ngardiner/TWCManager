# Default Policies

TWCManager ships with a set of four default policies which can be controlled by
the web interface:

- **Charge Now** charges at the maximum speed supported by the connector for 24
  hours when requested by the web interface
- **Scheduled Charging** charges at a specified rate during a timeframe
  specified on the web interface
- **Track Green Energy** attempts to route excess solar production to your car's
  battery during hours when solar production is likely
- **Non-Scheduled Charging** charges at a specified rate (typically zero) at all
  other times

The basic properties of these policies are set through the web interface, but can
be further adjusted using the config file.

## Additional Restrictions

If you want to impose additional restrictions on when these policies run, use
the `restrictions` node in the config file.  For example:

    "restrictions":{
      "Charge Now":{
        "match":[ "modules.TeslaPowerwall2.gridStatus" ],
        "condition":[ "eq" ],
        "value":[ true ]
      }
    }

This prevents the Charge Now policy from matching when the Powerwall EMS reports that
there is a utility outage.  See a more detailed description of policy restrictions
in the custom policy section.

Note:
: If no policy matches, the last policy chosen continues to apply despite its
  conditions no longer matching.  This is probably not what you want.  This
  cannot happen unless additional restrictions are added to the "Non-Scheduled
  Charging" policy or you have fully replaced the set of policies. Therefore,
  neither of these is recommended.

## Charge Limits

Each of these policies has the ability to apply a different charge limit to your
vehicle when the policy comes into effect.  For instance, you might charge to
50% during scheduled charging to ensure the car always has plenty of range, but
charge up to 90% if excess solar production permits.

These limits apply to cars at home.  They are applied to cars at home when the
policy changes, and to cars which arrive while the policy is in effect.  The
car's original charge limit is remembered and restored when the car leaves or
when a new policy does not apply a limit.

TWCManager decides where each car is from events as they arrive.  Status
checks (is the car asleep or awake?) are free and never wake a car.  A charge
read happens when something changes, not on a clock, apart from a car charging
at home.  A car that a live telemetry feed or a TWC covers is not watched.  See
Vehicle watch in [Settings](Settings.md).  (A "probably home" car with a limit
or charge command waiting may be woken and read over the paid Fleet API to
deliver it.)  The newest evidence wins, and a car is home, away, or "probably
home" (nothing says either way):

- **Home:** a TWC reports the car by VIN while it is plugged in; the car
  plugs in at a TWC, or over BLE, or plugs in with its position inside
  `atHomeRadius` of the home location (a fast charger or a cable-less plug
  doesn't count); the car is in BLE range; or it is parked inside the radius.
- **Away:** a position outside the radius, newer than the last evidence that
  it is home; or it is unplugged after that evidence.
- **Probably home:** a car that is driving, or has started driving or left BLE
  range since it was last seen at home, until a position or an unplug settles
  it.  A car that plugs in, is named by a TWC or draws current after its last
  driving report is no longer driving, even when the drive's end was never
  reported.  Probably-home cars are counted in `numCarsAtHome` and
  `minBatteryLevelAtHome` below, but a charge limit waits for them until they
  plug in or are confirmed home.

A Gen2 TWC reports status 00 both when a car leaves and when it wakes up, so a
status change (a 00, the TWC's maximum amps dropping to 0 during one, or a
change between plugged and not) only makes TWCManager check the car, about 20
seconds after the first such change and never waking it.  A car awake at its
limit can flicker between statuses for minutes; that is checked once, while
every change to 00 at 0 A (how an unplug looks) is checked.  A live feed
(TeslaMate or Fleet Telemetry) that reported the plug since the change answers
by itself.  Otherwise BLE's sleep-safe check runs: a sleeping car is still
plugged in, since unplugging wakes it, and so is one the check cannot tell is
awake (a charge read might wake it); an awake one gets a BLE charge read.
Otherwise the Tesla API reads the car only if its free online check finds it
awake.  So a Fleet-API-only install, or one whose BLE is down, pays for a read
when a check finds the car awake, about one per real plug event.  A check that
can't tell runs once more two minutes after the change, since the cloud can
take a minute to learn that an unplug woke the car.  A car nothing can check
is never treated as unplugged by the TWC alone.  The log
shows each checked change and the answer (`TWC <id>: 03 → 00, max ... A:
checking <VIN>`, `TWC <id>: plugged in: ...`, `unplugged, <VIN> departs`).

A Gen2 TWC that reads no VIN names the car another way: the one car that
reported plugging in just now, else the one whose BLE charge read matches the
TWC's pilot and draw, else the one car in BLE range or parked inside the
radius.  When no car can be home (it left BLE range while away and has not
been heard since), the plug-in itself is the evidence that a car arrived:
one BLE range scan listens for every car, never waking any, and a car it
hears is home and can be named.  While the plug stays unnamed and draws
current, news of a car (BLE contact, or a plug report) tries again.  The log
says `<id>: no single car plugged in; left anonymous` once per plug-in.

Home is set or moved only from a fresh position read of a car: a position under 10 minutes old, by the fix's own GPS time, that the car actually reported (a feed's retained copy, redelivered at a restart or reconnect, never counts). That happens when a TWC reads the car's VIN, or when the car's position arrives over BLE. When no home is set yet, a fresh position that arrives while a TWC is naming the car sets it too. A position not read over BLE must also have been read after the car reached its TWC (its plug-in or the VIN read), so a read from before the drive home never moves home, and once home is set, only a BLE position (or the Settings page) moves it. Home is never set from a car's first position otherwise. A car-only install with no TWC and no BLE must set home on the Settings page (use the vehicle location button), or with `homeLat` and `homeLon` through the [setSetting API](modules/control_HTTP_API/setSetting.md). Until then TWCManager logs a warning once, and a car known only through vehicle APIs is never treated as home and gets no limit. `atHomeRadius` defaults to 1,000 feet.

A car's start and charge rate commands also need the car to be plugged in
here.  A TWC's own commands (start, stop, amps) are never held back by where a
car is.  Raising a car's limit may wake it, but lowering one never does, and
nothing wakes a car for a raise while its TWC or charger is offered 0 A.
When a car leaves, its original limit is sent wherever it is, without waking
it.

Known limits: a guest car that later plugs in to the same TWC can keep a car
that left idle counted as home until that car reports a position outside the
radius or starts driving, and a VIN a TWC rejected during a charge session
stays rejected until the car is unplugged.

Acceptable values are 50-100; -1 means not to apply a limit: the car is released
to its original limit, which is applied like any other limit.

These limits are not exposed through the web interface, but can be configured in
the `config.json` file:

- `chargeNowLimit`
- `scheduledLimit`
- `greenEnergyLimit`
- `nonScheduledLimit`

## Latching

Sometimes, the conditions that trigger a policy could cause those conditions no
longer to be true.  This does not occur with the built-in policy conditions, but
could with custom conditions.  For example, a policy that allows charging when
power is being exported could increase consumption and eliminate the export.

Alternatively, you might have a condition which occasionally fails to match. If
you restrict Track Green Energy to run only when generation is above a certain
level, a passing cloud might cause you to exit and later re-enter the policy.

To handle these cases, policies support latching.  When a policy is defined to
latch, the conditions are treated as continuing to be true for a specified
number of minutes after they last evaluated true.

Note:
: This does not prevent a policy change if an earlier policy's conditions become
  true.  It also does not prevent the Track Green Energy policy from deciding
  there is insufficient power to charge.

Caution:
: Exercise care with latching.  If a policy is restricted to apply only when the
  grid is online, but latches, it will continue operating during the beginning
  of a grid outage.

The Track Green Energy policy can be latched using the `greenEnergyLatch` value.
Custom policies can be latched using the `latch_period` attribute.

## Flexibility

Flex current (`greenEnergyFlexAmps`, `useFlexAmpsToStartCharge` and a policy's
`allowed_flex` attribute) is not supported (1.4.1). The keys are ignored.

## Planned charges

When the Schedule's timing is "finish by the end of the window" (see
[Charge Scheduling](Scheduling.md)), TWCManager starts each car when it needs
to and holds it at the rate it needs.  Some policies pause that plan while they
apply, and every car follows the policy instead.  A car that had started picks
up again when the policy ends.

These pause a planned charge by default:

- every `emergency` policy
- **Charge Now**
- with a `policy.override` list, every entry above the one named **Scheduled
  Charging**

To change this for any entry, set `overrides_requests` on it.  This `before`
policy, which would otherwise not pause the plan, does:

    "extend": {
      "before": [
        { "name": "Low Battery Boost",
          "match": [ "modules.TeslaAPI.minBatteryLevelAtHome" ],
          "condition": [ "lt" ],
          "value": [ 20 ],
          "charge_amps": "settings.chargeNowAmps",
          "overrides_requests": true
        }
      ]
    }

Set it to `false` on an `emergency` policy that should leave the plan alone.

## Webhooks

If you want to trigger external actions based on TWCManager state changes
(home automation, IFTTT, etc.), you can define a set of webhooks on each
policy.  The URL you supply will receive a POST with the TWCManager status
on the event you select.

For each policy, the events are:

- "enter" when the policy becomes selected
- "start" when a vehicle begins charging with this policy selected
- "stop" when a vehicle stops charging with this policy selected
- "exit" when the policy is no longer selected

For example, suppose Scheduled Charging is configured to charge for one hour
beginning at midnight.  Two vehicles are connected, and one reaches its charge
limit during this time.  The events fired would be:

- "enter" for Scheduled Charging at midnight
- "start" for Scheduled Charging when a vehicle begins charging shortly after
  midnight; occurs twice
- "stop" for Scheduled Charging when the first vehicle reaches its charge limit
- "exit" for Scheduled Charging at 1 AM
- "enter" for Non Scheduled Charging at 1 AM
- "stop" for Non Scheduled Charging shortly after 1 AM when the second
  vehicle stops due to the policy change

Note that stops which occur due to the policy change will be attributed to the
new policy.

Webhooks can be set for built-in policies using the `webhooks` node under
`policy.extend` in the `config.json` file.  For example:

    "webhooks": {
      "Scheduled Charging": {
        "start": "http://IP/apps/api/737/trigger?access_token=TOKEN",
        "exit": "http://IP/apps/api/866/trigger?access_token=TOKEN",
        "stop": "http://IP/apps/api/866/trigger?access_token=TOKEN",
      }
    }

For custom policies, they can be set using the `webhooks` property of the
policy.

# Defining Custom Policies

If you wish to add additional policies, they can be specified in the
`config.json` file as well.

## Anatomy of a Policy

Here is a simple policy:

    { "name": "Storm Watch",
      "match": [ "modules.TeslaPowerwall2.gridStatus", "modules.TeslaPowerwall2.stormWatch" ],
      "condition": [ "eq", "eq" ],
      "value": [ true, true ],
      "charge_amps": "settings.chargeNowAmps",
      "charge_limit": 90
    }

The values in a policy definition are:

- `name`: The name of the policy, shown in the console output of TWCManager
- `match`:  An array of policy values to be tested
- `value`:  A corresponding array of values to be tested against
- `condition`:  An array of relationships between `match` and `value` elements for the
  policy to apply
- `charge_amps`:  The maximum current to permit while the policy is in effect
- `charge_limit`:  The charge limit to apply to vehicles while the policy is in
  effect (optional)
- `background_task`:  A background task to be run periodically while the policy
  is in effect (optional)
- `latch_period`:  If the conditions for this policy are ever matched, treat
  them as matched for this many minutes, even if they change. (optional)
- `webhooks`:  An object containing desired webhooks for the policy.  See above.

### Policy Values

`match` and `value` can contain several different properties to check.

- Literal strings or numbers
- `now`: The current time as seconds past the epoch
- `tm_hour`:  The current hour as an integer (0-23)
- `config.*`: Retrieves a value from `config.json`
- `settings.*`:  Retrieves a value from `settings.json`
- `modules.*`:  Retrieves a value exposed by the specified module.  Some useful
  module properties are:
  - From `TeslaPowerwall2`:
    - `gridStatus`:  `True` if the grid is up and working properly; `False` if
      disconnected
    - `batteryLevel`:  Current charge state (0-100); note that this does not
      precisely match the value displayed in the Tesla app
    - `operatingMode`:  Current operating mode; one of `self_consumption`,
      `backup`, or `autonomous` (Advanced Time-of-Use)
    - `reservePercent`:  The percentage to reserve for backup events
    - `stormWatch`:  Whether Storm Watch is currently in effect
    - `touPeriod`:  The rate-plan period in effect now, from the tariff set in
      the Tesla app (for example `ON_PEAK`, `PARTIAL_PEAK`, `OFF_PEAK` or
      `SUPER_OFF_PEAK`); empty until the tariff has been read.  Needs the Tesla
      API with a token that can read energy data, and refreshes every
      `cloudUpdateInterval`.  With only an Owner API token, periods follow the
      time zone of the computer running TWCManager rather than the site's
  - From `TeslaAPI`:
    - `numCarsAtHome`:  The number of (Tesla) vehicles currently believed to be
      at home, including those that are only probably home
    - `minBatteryLevelAtHome`:  The lowest battery level (0-100) of any Tesla
      currently believed to be at home (probably-home cars included); `10000` if
      unknown / no cars are home.
  - From a Pricing module (`StaticPricing`, `aWATTarPricing`, `AmberPricing`,
    `TeslaPricing`;
    see [Pricing Modules](modules/Pricing.md)), when one is configured:
    - `importPrice`:  The current electricity import price, in currency per kWh.
      With wholesale providers this can be negative.
    - `exportPrice`:  The current export (feed-in) price, in currency per kWh.
    - `spikeStatus` / `renewables` (Amber only):  The wholesale spike state and
      the current renewables percentage.
    - `cheapWindowActive` (forecasting modules: Amber, aWATTar, Tesla):  `1` while the
      current time is inside the cheapest forecast window (requires a
      `cheapWindow` to be configured on the module), otherwise `0`.
    - `forecastMinPrice` / `forecastMaxPrice` (forecasting modules):  The lowest
      and highest import price across the forecast horizon.
- Sub-lists

(Policies see only these aggregate properties of all vehicles at home, not
the car on a particular TWC.)

### Comparisons

The comparisons which can be employed are:

- `gt`: Match must be greater than value
- `gte`: Match must be greater than or equal to value
- `lt`: Match must be less than value
- `lte`: Match must be less than or equal to value
- `eq`: Match must be equal to value
- `ne`: Match must not be equal to value
- `false`: Never true, regardless of values
- `none`: Always true, regardless of values

### Grouping of Requirements

The top-level list of requirements are AND'd together.  If a sub-list is used,
the sub-list is OR'd together; further sub-lists continue to alternate AND/OR.
Here is a more complex policy which combines conditions:

    { "name": "Powerwall Full",
      "match": [
        "modules.TeslaPowerwall2.batteryLevel",
        [ "modules.TeslaPowerwall2.exportW",
          "modules.TeslaPowerwall2.gridStatus" ] ],
      "condition": [ "gte", [ "gte", "eq" ] ],
      "value": [ 95, [ 1500, false ] ],
      "charge_amps": "config.minAmpsPerTWC",
      "charge_limit": 90,
      "latch_period": 30
    }

This policy will match when the Powerwall battery level is at least 95%, and either
power is being exported to the grid or the grid is unavailable.

### Background Tasks

Most policies will not require a background task.  There are two exceptions:

- If defining a policy that behaves like **Track Green Energy**, the background
  task `checkGreenEnergy` will track generation and consumption metrics from the
  configured EMS plugins.  Do not set `charge_amps`; the background task will
  update it each time it runs.
- If defining a policy that depends on `modules.TeslaAPI.minBatteryLevelAtHome`,
  the vehicle watch reads a charging car's battery level on the paid Fleet API
  every `cloudChargingReadSecs`; without such a policy it makes no paid reads
  while a car charges (see Vehicle watch in [Settings](Settings.md)).

## Policy Extension Points

The simplest way to extend the default policies is to insert additional ones.
There are three extension points:

- `emergency` defines policies which apply before **Charge Now**, meaning they
  override explicit user commands.  Define policies here which should abort a
  manual charge command, such as not charging during a grid outage.
- `before` defines policies which apply between **Charge Now** and **Scheduled
  Charging**.  Define policies here which are exceptions to your normal schedule,
  such as charging at full speed when the battery is extremely low.
- `after` defines policies which apply between **Track Green Energy** and
  **Non-Scheduled Charging**.  Define policies here which augment your daily
  schedule.

For example, this `emergency` policy stops charging during the peak periods of
your rate plan while the grid is up, even if Charge Now was requested.  The
periods come from the tariff in the Tesla app, so a critical-peak day added
there is followed too:

    "extend": {
      "emergency": [
        { "name": "Peak Electricity",
          "match": [ "modules.TeslaPowerwall2.gridStatus",
            [ "modules.TeslaPowerwall2.touPeriod",
              "modules.TeslaPowerwall2.touPeriod" ] ],
          "condition": [ "eq", [ "eq", "eq" ] ],
          "value": [ true, [ "ON_PEAK", "PARTIAL_PEAK" ] ],
          "charge_amps": 0
        }
      ]
    }

### Price-based charging

If a Pricing module is configured (see [Pricing Modules](modules/Pricing.md)), the current
price is available to policy as `modules.<Module>.importPrice` /
`.exportPrice`.  Because this works through the generic `modules.*` mechanism, no
special configuration is needed beyond enabling a pricing module and writing the
policy.

This `emergency` policy stops charging whenever the live import price rises above
a ceiling you set in `config.maxImportPrice`:

    "extend": {
      "emergency": [
        { "name": "Import Price Too High",
          "match": [ "modules.AmberPricing.importPrice" ],
          "condition": [ "gt" ],
          "value": [ "config.maxImportPrice" ],
          "charge_amps": 0
        }
      ]
    }

Price rules fail safe: if the pricing module is not loaded, the `modules.*`
reference does not resolve to a number and the comparison will not match, so
charging is unaffected.

#### Charging in the cheapest forecast window

A pricing module that offers the `Forecasting` capability (Amber, aWATTar, or
Tesla for the rate plan set in the Tesla app) can look
ahead over the price forecast and tell policy when the current time is inside
the cheapest contiguous block of the day.  Configure a `cheapWindow` on the
module (the number of hours you need, with optional local-time bounds), then
reference `modules.<Module>.cheapWindowActive` in a policy:

    "pricing": {
      "Amber": {
        "enabled": true,
        "token": "...",
        "cheapWindow": { "hours": 5, "startHour": 22, "endHour": 7 }
      }
    }

    "extend": {
      "before": [
        { "name": "Charge in cheapest window",
          "match": [ "modules.AmberPricing.cheapWindowActive" ],
          "condition": [ "eq" ],
          "value": [ 1 ],
          "charge_amps": "settings.scheduledAmpsMax",
          "charge_limit": -1
        }
      ]
    }

With the example above, the module finds the cheapest 5-hour block between 10pm
and 7am and sets `cheapWindowActive` to `1` while the car is in
it, so charging only runs during the cheapest part of the night.  As with the current
price, if forecasting is not available the reference does not resolve and the
rule simply does not match.

## Policy Replacement

If you have unusual policy requirements, you can instead replace the built-in
policies.  Note that if you still need any of the default policies, you will
need to re-define them yourself.  For your convenience, the default policies are
present in `config.json` to use as a starting point.

**This is not recommended.**  The default policies will be improved over time,
while your copies of them will be left unchanged.