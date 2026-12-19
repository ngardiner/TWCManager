import json
import re
import threading
from TWCManager.EVSEController.Gen3TWCs import Gen3TWCs
from TWCManager.Vehicle.Providers.Gen3TWCProvider import Gen3TWCProvider
from TWCManager.Vehicle.Providers.Order import ProviderOrder
from TWCManager.Vehicle.Providers.WallConnectorVins import WallConnectorVinReader
from TWCManager.Vehicle.Registry.VehicleRegistry import VehicleRegistry
from tests.unit.teslaapi_helpers import VIN
from tests.unit.teslatokens import new_api, owner_token
from unittest.mock import MagicMock, Mock, patch

VIN1 = "5YJ3E1EA1KF000001"
VIN2 = "5YJ3E1EA1KF000002"
IP1, IP2 = "10.0.0.1", "10.0.0.2"


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def make(ips=(IP1,), clock=None):
    m = Mock()
    m.vehicleRegistry = VehicleRegistry({}, clock=clock or Clock())
    m.getSlaveTWCs.return_value = []
    m.config = {
        "config": {"defaultVoltage": 240},
        "controller.Gen3TWCs": {
            "enabled": True,
            "devices": [{"ip": ip, "fuseAmps": 48, "phases": 1} for ip in ips],
        },
    }
    with patch.object(Gen3TWCs, "_start_server"):
        ctl = Gen3TWCs(m)
    ctl.setHouseWatts = Mock()
    return m, ctl, Gen3TWCProvider(ctl, m)


def headroom(ctl):
    # The first unit's headroom in amps under the published house load
    return round(ctl.devices()[0].fuseAmps - ctl._servedLoad(), 2)


def vitals(unit, connected, amps=0.0, state="charging"):
    resp = MagicMock()
    resp.__enter__.return_value.read.return_value = json.dumps(
        {
            "vehicle_connected": connected,
            "vehicle_current_a": amps,
            "grid_v": 240.0,
            "evse_state": state,
        }
    ).encode()
    with patch("urllib.request.urlopen", return_value=resp):
        return unit.refreshVitals()


DIN = "1457768-02-G--TG123"


PRODUCTS = {"response": [{"energy_site_id": 7, "site_name": "Home"}]}


def live(vin=VIN, din=DIN):
    return {
        "response": {
            "wall_connectors": [{"din": din, "vin": vin, "wall_connector_state": 2}]
        }
    }


def setupWithVins(requests_mock, status=200, vin=VIN, din=DIN):
    m, ctl, p = make()
    m.config["vehicle"] = {"teslaAPI": {"enabled": True}}
    m.tokenSyncEnabled.return_value = False
    m.modules = {}
    m.settings = {}
    m.settingsLock = threading.RLock()
    api = new_api(master=m)
    api.storeToken(owner_token())
    reg = m.vehicleRegistry
    requests_mock.get(re.compile(r".*/api/1/products$"), json=PRODUCTS)
    requests_mock.get(
        re.compile(r".*/energy_sites/7/live_status$"),
        status_code=status,
        json=live(vin, din) if status == 200 else {},
    )
    m.providerOrder = ProviderOrder(m)
    [m.providerOrder.register(x) for x in api.providers()]
    ctl.vinReader = WallConnectorVinReader(m, m.providerOrder, clock=Clock())
    (u,) = ctl.devices()
    u.device_cfg["din"] = din
    return api, reg, ctl, u
