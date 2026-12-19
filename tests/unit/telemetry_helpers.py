import pytest
from TWCManager.Vehicle.Registry.VehicleRegistry import VehicleRegistry
from TWCManager.Vehicle.Telemetry import TelmetryBase
from TWCManager.Vehicle.TeslaMateVehicle import TeslaMateVehicle
from tests.unit.teslatokens import FakeMaster, new_api, owner_token, wire_reads
from unittest.mock import Mock

VIN = "5YJ3E1EA1KF000001"


class Probe(TelmetryBase):
    configName = "Probe"
    unmappedRetrySecs = 3600
    events = {"charge_limit_soc": ["chargeLimit", int], "latitude": ["lat", float]}

    def scheduleUnmappedRetry(self, delay=None):
        self.scheduled = True


def make(cls=Probe, carapi=None, vins=None, clock=None):
    reg = VehicleRegistry({}, **({"clock": clock} if clock else {}))
    master = Mock()
    master.vehicleRegistry = reg
    master.config = {"config": {}, "vehicle": {cls.configName: {"enabled": True}}}
    master.getModuleByName = Mock(return_value=carapi)
    t = cls(master)
    if vins is not None:
        t.carVINs = vins
    return t, reg


@pytest.fixture
def teslamate(monkeypatch):
    """A real TeslaAPI car and a TeslaMate feed on one registry (real clock)."""
    monkeypatch.setattr(TeslaMateVehicle, "loadCarVINs", lambda self: {"7": VIN})
    monkeypatch.setattr(
        TeslaMateVehicle, "doSyncTokens", lambda self, firstrun=False: None
    )
    master = FakeMaster()
    master.vehicleRegistry = VehicleRegistry({})
    api = new_api(master=master)
    wire_reads(master.vehicleRegistry, *api.providers())
    api.addVehicle({"id": 1, "vin": VIN, "display_name": "C"})
    # The Owner API token TeslaMate syncs: the Owner provider can read.
    api.storeToken(owner_token(), "", "synced")
    # A cloud call returns nothing usable; tests assert it is never made.
    api.get_car_api = Mock(return_value=(False, None))
    master.config["vehicle"]["TeslaMate"] = {"enabled": True}
    tm = TeslaMateVehicle(master)
    tm.mqttConnect(Mock(), None, None, 0)
    tm.applyDataToVehicle("7", "display_name", "C")
    return tm, api, master.vehicleRegistry
