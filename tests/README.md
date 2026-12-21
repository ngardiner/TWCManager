# Tests

Run these checks before you push. CI runs them on each pull request, in
the "Integration Test Suite" workflow (`.github/workflows/test_suite.yml`).

```bash
pip install -r requirements.txt -r requirements-test.txt
python contrib/lint_rules.py         # source rules no test can check by running code
pytest tests/unit/                   # unit tests, no network and no hardware
node --test "tests/js/*.test.js"     # web page logic, Node 22, no npm packages
```

CI also runs the integration tests. They need a running TWCManager.
See [Integration tests](#integration-tests).

CI runs the Python checks on Python 3.8, 3.9, 3.10 and 3.11. Use syntax and
library calls that Python 3.8 supports.

A test must fail when the behavior it covers breaks. A test that only
repeats a constant, checks a mock, or greps the source does not do this.

## Layout

| Path | What it holds | How it runs |
|---|---|---|
| `unit/` | Unit tests. Most build real TWCManager objects and fake HTTP, serial, subprocesses and the clock. | `pytest tests/unit/` |
| `integration/` | Tests that call the HTTP API of a running TWCManager. | `pytest tests/integration/`, with TWCManager running |
| `js/` | Tests for `lib/TWCManager/Control/static/js/`. | `node --test "tests/js/*.test.js"` |
| `scenarios/` | JSON scenarios for `scenario_runner.py`, and a template for regression tests in `scenarios/bugs/`. No test uses the scenarios yet. | `pytest tests/scenarios/` |
| `API/`, `EMS/` | Scripts that run against a live TWCManager and a local MQTT broker. pytest does not collect them: they do their work when they are imported. | `tests/Makefile` |
| `docker/` | A test image with MariaDB and Mosquitto. | See [Docker](#docker) |
| `fixtures/` | `twc_scenarios.json`, read by the `test_scenarios` and `dummy_twc_scenario` fixtures. | |
| `pre-flight/`, `scripts/` | Environment checks and database setup for `tests/Makefile`. | `tests/Makefile` |

`tests/conftest.py` excludes `API/` and `EMS/` from collection. So
`pytest tests/` runs the unit, integration and scenario tests. The
integration tests fail if no TWCManager is running.

## Unit tests

```bash
pytest tests/unit/                                    # all
pytest tests/unit/test_policy.py                      # one file
pytest tests/unit/test_policy.py::test_name           # one test
pytest tests/unit/ -n auto                            # in parallel (pytest-xdist)
```

The root `conftest.py` puts `lib/` on `sys.path` and adds the custom log
levels. `pytest.ini` sets a 300 s timeout for each test.

### Shared helpers

Helpers that more than one test file uses are in `tests/unit/*_helpers.py`.
A test module does not import another test module: `contrib/lint_rules.py`
checks this. Look for a helper before you write new setup code.

| Module | Builds |
|---|---|
| `charging_helpers.py` | A real master with Gen2 or Gen3 TWCs, a power budget and cars |
| `gen2_helpers.py` | A real Gen2 heartbeat driver (`drive`, `offersThenBeat`) |
| `gen3_helpers.py` | A Gen3 controller with Wall Connector vitals on `requests_mock` |
| `reconcile_helpers.py` | A settable clock, providers with scripted outcomes, and a provider order |
| `command_helpers.py` | Counters for paid Tesla API requests and commands on `requests_mock` |
| `vehicle_helpers.py` | A master with vehicles in the registry |
| `provider_helpers.py` | One provider of each type, ready or not ready |
| `teslaapi_helpers.py`, `teslatokens.py` | TeslaAPI masters, Fleet responses and JWTs shaped like real tokens |
| `teslamate_helpers.py`, `telemetry_helpers.py` | TeslaMate and Fleet Telemetry modules with a fake database |
| `ble_helpers.py` | A TeslaBLE module and scanner |
| `presence_helpers.py`, `watch_helpers.py` | Cars at home or away, and the vehicle watch |
| `settings_helpers.py` | A master that saves settings to a `tmp_path` |
| `web_helpers.py`, `live_helpers.py` | HTTP handlers and page renders without a server |
| `powerwall_helpers.py` | A Powerwall 2 EMS module |
| `twcmanager_helpers.py` | One function compiled from `lib/TWCManager/TWCManager.py`, which starts TWCManager when it is imported |

`tests/unit/conftest.py` makes these available to every unit test:

- An autouse fixture that removes the 15 s wait of the cached Fleet read.
- The `teslamate`, `fake_db` and `refresh_endpoints` fixtures.

## Integration tests

The integration tests call `http://127.0.0.1:8088/api`. Start TWCManager
from the repository root with the test configuration, then run the tests:

```bash
mkdir -p /tmp/twcmanager/log /tmp/twcmanager/csv
cp etc/twcmanager/.testconfig.json config.json
python -c "import sys; sys.path.insert(0, 'lib'); from TWCManager.TWCManager import *" &
pytest tests/integration/
kill %1
rm config.json
```

- TWCManager reads `/etc/twcmanager/config.json` first. If that file
  exists, it ignores `config.json` in the current directory.
- The test configuration uses the Dummy interface, so no TWC is needed. It
  keeps settings in `/tmp/twcmanager`.
- The `wait_for_twcmanager` fixture waits up to 120 s for the API.
- CI also starts a MariaDB service for the MySQL logging module. Without it,
  TWCManager logs a connection error for that module and the tests still
  run.

### Fixtures

These fixtures are in `tests/conftest.py`:

| Fixture | Use |
|---|---|
| `api_get(endpoint)`, `api_post(endpoint, **kwargs)` | Send a request to the API. Both wait for TWCManager first. |
| `api_client` | The `requests.Session` that they use, with retries. |
| `wait_for_condition(func, timeout=30)` | Poll until `func()` is true, or fail. |
| `test_scenarios`, `dummy_twc_scenario(name)` | Read `fixtures/twc_scenarios.json`. |
| `run_scenario(path)` | Run a JSON scenario from `scenarios/` through `ScenarioEMS`. |

Take expected values from the test configuration and the Dummy interface,
and write them as literals.

## Live harness (`tests/Makefile`)

`make tests` from the repository root runs `tests/Makefile`. It installs
Mosquitto and MySQL with `apt-get`, starts TWCManager, then runs the scripts
in `API/` and `EMS/`. It expects a container image with Python in
`/home/docker/.pyenv`, and it uses `sudo`. Run it only in a disposable
machine.

## Docker

```bash
docker build -f tests/docker/Dockerfile -t twcmanager-test .
docker run --rm twcmanager-test
```

The image starts MariaDB and Mosquitto, then runs its command (by default
`pytest tests/ -v`). It does not start TWCManager, so the integration tests
in it fail unless you start one first. CI builds this image but does not
run tests in it.

## Formatting

After a merge to `main`, the "Automatically format sources" workflow runs
Black on the Python code (not on `tests/` or `setup.py`) and commits the
result. You can run `black --exclude="setup.py|tests/*" .` before you push
to keep that commit empty.
