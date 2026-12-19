import pytest
import re
import requests
import time
from TWCManager.Vehicle.TeslaBLE import TeslaBLE
from requests_mock import ANY
from tests.unit.gen2_helpers import VIN, drive as heartbeat
from tests.unit.reconcile_helpers import HOME, listApi, placeAt, runPending, setup
from unittest.mock import Mock, patch

VIN2 = "5YJ3E1EA1KF000002"


FLEET = "https://fleet-api.prd.na.vn.cloud.tesla.com/api/1/vehicles/"


OWNER = "https://owner-api.teslamotors.com/api/1/vehicles/"


def counts(requests_mock):
    # Every request, by kind: the paid three, Home Assistant service calls,
    # the free vehicle list and online check, and anything else
    out = dict.fromkeys(
        ("vehicle_data", "wake_up", "command", "ha", "free", "cached", "other"), 0
    )
    for q in requests_mock.request_history:
        path = q.url.split("?")[0]
        if "fleet-api" not in path and re.search(
            r"/(vehicle_data|wake_up|command/)", path
        ):
            # The Owner API bills nothing
            out["free"] += 1
        elif "/command/" in path:
            out["command"] += 1
        elif path.endswith("/wake_up"):
            out["wake_up"] += 1
        elif path.endswith("/vehicle_data_cached"):
            # The free snapshot read: billed nothing
            out["cached"] += 1
        elif path.endswith("/vehicle_data"):
            out["vehicle_data"] += 1
        elif "/api/services/" in path:
            out["ha"] += 1
        elif re.search(r"/api/1/(vehicles|products)(/[^/]+)?$|/live_status$", path):
            out["free"] += 1
        else:
            out["other"] += 1
    return out


def paid(requests_mock):
    c = counts(requests_mock)
    return (c["vehicle_data"], c["wake_up"], c["command"])


def commands(requests_mock):
    return [
        q.url.split("?")[0].rsplit("/", 1)[-1]
        for q in requests_mock.request_history
        if "/command/" in q.url
    ]


class FleetCar:
    # The car as the Fleet API sees it: asleep until woken (or awake), with
    # its charge state; commands answer per a script (status, result, reason)
    def __init__(
        self,
        requests_mock,
        vin=VIN,
        state="asleep",
        limit=50,
        charging="Stopped",
        soc=40,
        at=HOME,
        wakes=True,
        script=None,
        api=FLEET,
    ):
        self.vin, self.state, self.wakes = vin, state, wakes
        self.charge = {
            "charge_limit_soc": limit,
            "charging_state": charging,
            "battery_level": soc,
            "charge_current_request": 32,
            "charger_pilot_current": 32,
            "scheduled_charging_pending": False,
        }
        self.at, self.script = at, list(script or [(200, True, "")])
        self.shift = None
        base = api + vin
        requests_mock.get(
            base, json=lambda req, ctx: {"response": {"state": self.state, "vin": vin}}
        )
        requests_mock.post(base + "/wake_up", json=self._wake)
        requests_mock.get(base + "/vehicle_data", json=self._data)
        # No snapshot to read: the free read before the paid one finds nothing
        requests_mock.get(base + "/vehicle_data_cached", status_code=404, json={})
        requests_mock.post(
            re.compile(re.escape(base) + r"/command/.*"), json=self._command
        )

    def _wake(self, req, ctx):
        if self.wakes:
            self.state = "online"
        return {"response": {"state": self.state}}

    def _data(self, req, ctx):
        if self.state != "online":
            ctx.status_code = 408
            return {"response": None, "error": "vehicle unavailable"}
        return {
            "response": {
                "drive_state": {
                    "latitude": self.at[0],
                    "longitude": self.at[1],
                    "shift_state": self.shift,
                },
                "charge_state": dict(self.charge),
                "vehicle_state": {},
            }
        }

    def _command(self, req, ctx):
        if self.state != "online":
            ctx.status_code = 408
            return {"response": None, "error": "vehicle unavailable"}
        status, result, reason = (
            self.script.pop(0) if len(self.script) > 1 else self.script[0]
        )
        ctx.status_code = status
        if status != 200:
            return {"response": None, "error": "x"}
        if result:
            name = req.url.rsplit("/", 1)[-1]
            body = req.json() if req.body else {}
            if name == "set_charge_limit":
                self.charge["charge_limit_soc"] = body["percent"]
            elif name == "charge_start":
                self.charge["charging_state"] = "Charging"
            elif name == "charge_stop":
                self.charge["charging_state"] = "Stopped"
        return {"response": {"result": result, "reason": reason}}


@pytest.fixture(autouse=True)
def quiet(monkeypatch, requests_mock):
    # No real sleeps (wake settle, low-amps repeat, BLE quick retry), and any
    # URL nothing else answers is counted under "other", never raised
    import TWCManager.Vehicle.Providers.TeslaAPIProviders as providers
    import TWCManager.Vehicle.TeslaAPI as teslaapi
    import TWCManager.Vehicle.TeslaBLE as teslable

    for module in (teslaapi, teslable, providers):
        monkeypatch.setattr(module.time, "sleep", lambda s: None)
    requests_mock.register_uri(ANY, ANY, status_code=599, json={})


def install(
    fleet=False,
    owner=False,
    policy=None,
    held=None,
    at=HOME,
    located=True,
    signing=None,
):
    # A real master, store and reconciler on a test clock; a real TeslaAPI
    # with the given token slots, the car listed and placed by TeslaMate's
    # free position
    m, r, v, c = setup(here=False)
    if policy:
        m.settings["commandPolicy"] = policy
    api = listApi(m, VIN, fleet, owner, signing) if fleet or owner else None
    if located:
        placeAt(m, v, at)
    if held:
        m.heldLimits.set(VIN, *held)
    return m, r, v, c, api


def realBle(m, answers="ok", vins=(VIN,), ping=True):
    # The real TeslaBLE module; only the tesla-control run is replaced.
    # answers: an output string, None (the radio does not answer: a timeout,
    # which the module retries once), or a callable(command, args). ping:
    # the body-controller-state answer (True: VCSEC answered awake; False;
    # or a callable(vin)), recorded in b.pings
    m.settings.setdefault("Vehicles", {}).update(
        {vin: {"privKey": "x"} for vin in vins}
    )
    m.config["config"]["teslaControlPath"] = "/bin/true"
    with patch.object(TeslaBLE, "_start_dbus_session"), patch.object(
        TeslaBLE, "_cleanup_stale_pipe"
    ):
        b = TeslaBLE(m)
    b.sendPrivateKey = Mock(return_value=True)
    b._ensure_pipe_closed = Mock()
    b.runs, b.answers = [], answers

    def run(vin, command, args=None):
        b.runs.append((vin, command, args))
        out = b.answers(command, args) if callable(b.answers) else b.answers
        b._failure.transient = out is None
        return out

    b._sendCommand_internal = run
    b._fetch_state_json = lambda vin, kind: None
    b.pings = []

    def _ping(vin, scan=True):
        b.pings.append(vin)
        if ping is True:
            m.vehicleRegistry.get(vin).observe("state", "online", "TeslaBLE")
        return ping(vin) if callable(ping) else ping

    b._runPing = _ping
    for p in b.providers():
        m.providerOrder.register(p)
    for vin in vins:
        m.vehicleRegistry.getOrCreate(vin, "t").claim("TeslaBLE", True, "paired")
    return b


def bleCommands(b, vin=VIN):
    return [cmd for v, cmd, args in b.runs if v == vin]


def realHa(m, requests_mock, *cars):
    # The real HomeAssistant module, its REST session on requests_mock (every
    # service call answers 200); cars are (vin, entity map)
    from TWCManager.Vehicle.HomeAssistant import HaVehicle, HomeAssistant

    m.config["vehicle"] = dict(
        m.config.get("vehicle", {}),
        HomeAssistant={"enabled": True, "url": "http://ha", "longLivedToken": "x" * 40},
    )
    with patch("TWCManager.Vehicle.HomeAssistant.requests.Session"), patch.object(
        HomeAssistant, "_discover_vehicles"
    ):
        ha = HomeAssistant(m)
    ha._session = requests.Session()
    requests_mock.post(re.compile(r"http://ha/api/services/.*"), json=[])
    for p in ha.providers():
        m.providerOrder.register(p)
    for vin, entities in cars:
        m.vehicleRegistry.getOrCreate(vin, "t").attach(
            "HomeAssistant", HaVehicle("Car", vin, "d-" + vin, entities)
        )
    return ha


def passes(r, c, seconds, step=10, each=None):
    for _ in range(int(seconds / step)):
        c.t += step
        if each:
            each()
        r.pass_()


def wakeUps(requests_mock):
    # wake_up requests on either API (counts() bills only the Fleet API's)
    return sum(q.url.endswith("/wake_up") for q in requests_mock.request_history)


TM = "TeslaMateVehicle"


def push(v, c, gap=1, **fields):
    # Pushed telemetry, each batch at its own time
    c.t += gap
    for field, value in fields.items():
        v.observe(field, value, TM)


def gen2(monkeypatch, m, c, vin=VIN, maxA=32.0):
    # The serial thread's clock is the test's; the TWC links at 03 with the
    # car's max amps and, given a vin, names the car by its VIN read
    monkeypatch.setattr(time, "time", c)
    s = m.getSlaveTWCs()[0]
    heartbeat(m, s, 0.0, state=0x03, amps_max=maxA)
    if vin:
        s.currentVIN = vin
        m.recordVehicleVIN(s)
        s.currentVIN = ""
    return s


def attributeQueued(m):
    # What the BLE worker does with the serial thread's attribution jobs
    runPending(m.reconciler.ble)


def chargeRead(**cars):
    # BLE's charge state per VIN: (chargingState, pilot amps); None for a
    # car the radio does not answer
    def fetch(vin, kind):
        if kind != "charge" or cars.get(vin) is None:
            return None
        state, pilot = cars[vin]
        cs = {"chargingState": {state: {}}, "chargerPilotCurrent": pilot}
        return {"chargeState": dict(cs, chargerActualCurrent=0)}

    return fetch
