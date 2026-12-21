# Vehicle

Cars are the costly part of TWCManager. A read can wake a car, and a Fleet API request costs money. Each job below has one owner. Put a change in the part that owns its job.

## Who owns what

- `Registry/`: every car TWCManager knows, keyed by VIN, with each field as its sources observed it (`observe`, `latest`). Modules record what they read here. Nothing else keeps a list of cars.
- `Providers/`: what each channel (Gen2 TWC, Gen3 TWC, BLE, Owner API, Fleet API, Home Assistant) can do for a car, at what cost and how often. `Capability.py` names the operations. A Vehicle module declares its providers in `providers()`. `Order.py` walks them cheapest first.
- `Reconcile/`: desired state and the reconciler.
  - Policy, the distributor and plug-in or departure events write desired state (`master.desired.set`): a charge limit, charging on or off, amps.
  - The reconciler thread alone turns desired state into commands, through the provider order. It decides when a paid request or a wake-up is allowed.
  - A provider command returns an `Outcome` (`Outcome.py`), never `None`, `True` or a dict.
- `Presence.py`: whether each car is home, away or unknown.
- `Watch.py`: when to read cars that no TWC names and no live feed reports. The control tick only decides what is due; the reads run on the reconciler's workers.
- `TeslaAPI.py`, `TeslaBLE.py`, `TeslaMateVehicle.py`, `FleetTelemetryMQTT.py`, `HomeAssistant.py`: the Vehicle modules. They talk to the outside and fill the registry.

The charging endpoints that use these cars are in `lib/TWCManager/EVSEInstance/`. `VehicleEndpoint` reads only the registry and writes desired amps. It never calls a provider, because the control tick must not wait for a car.

## Rules

- A command to a car runs on the reconciler. Write desired state and let the reconciler send it. The one exception is the debug page, which submits a single attempt (`ProviderOrder.debugCommand`). Do not call a provider or a Vehicle module's command method from anywhere else.
- `update_vehicle_data` is a paid read. Only the Tesla API providers call it. `contrib/lint_rules.py` checks this.
- `registry.forget` has one caller, which passes `ifUnattached=True`. `contrib/lint_rules.py` checks this.
- Registry, vehicle and desired-state locks are leaves. Never call a provider, a queue, the settings or any I/O while you hold one.
- Count requests in tests. A change in when or how often the code reads or commands a car needs a test that asserts the request and wake-up counts (`tests/unit/command_helpers.py`).
- Read the comment at the top of each file before you change it. Most files start with a short statement of what they own and what they promise.
