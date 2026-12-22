# Tests

Follow the skill `writing-tests` before you write or change a test.

## Suites

- `unit/`: the main suite. It uses no network and no hardware. Run `pytest tests/unit -n auto`.
- `integration/`: HTTP requests to a running TWCManager on port 8088, with the Dummy interface and MariaDB. CI starts it from `etc/twcmanager/.testconfig.json`.
- `js/`: the browser code in `lib/TWCManager/Control/static/js/`. Run `npm ci --prefix tests/js` once, then `node --test "tests/js/*.test.js"`. `live_dom.test.js` runs the page scripts in jsdom.
- `API/`, `EMS/`: scripts that `tests/Makefile` runs against a live TWCManager and an MQTT broker. pytest does not collect them.
- `scenarios/`: JSON scenarios for `run_scenario` in `tests/scenario_runner.py`. They need a running TWCManager.

## Helpers

Look in `tests/unit/*_helpers.py` before you write setup. Most needs have a helper:

- A real `TWCMaster`: `charging_helpers.real()`, `gen2_helpers.make()`.
- The Gen2 heartbeat, beat by beat, as the serial loop runs it: `gen2_helpers`.
- A registry and provider order on a small master: `vehicle_helpers.master()`, `vehicle_helpers.car()`.
- A settable clock, and providers that return scripted outcomes: `reconcile_helpers`, `gen3_helpers.Clock`.
- Counts of Tesla requests, paid requests and wake-ups through `requests_mock`: `command_helpers`.
- Tesla tokens and a TeslaAPI module: `teslatokens`, `teslaapi_helpers`.
- HTTP handlers without a server: `web_helpers`, `live_helpers.callAPI()`.

## Rules

- Shared setup goes in a `*_helpers.py` module or in `conftest.py`. A test module never imports another test module. `contrib/lint_rules.py` checks this.
- Replace only the edge: HTTP (`requests_mock`), the serial port, the `tesla-control` process and the clock. Keep `TWCMaster`, the registry, the reconciler and the providers real.
- Never sleep for real time and never use the network. Patch the clock or the wait (see `tests/unit/conftest.py`).
- When a test cost or wake-up matters, count the requests. Assert the count.
- To record a known bug, use `pytest.mark.xfail(strict=True, reason=...)`. The reason says what is wrong. Do not skip the test.
- Take the expected value from the protocol, the vendor's API documentation or a hand calculation. Never take it from the code under test.
