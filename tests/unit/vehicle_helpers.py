from types import SimpleNamespace
from unittest.mock import Mock

from TWCManager.Vehicle.Providers.Order import ProviderOrder
from TWCManager.Vehicle.Registry.VehicleRegistry import VehicleRegistry
from tests.unit.reconcile_helpers import AWAY, HOME, placeAt


def commands(vehicle):
    """Whether any of the vehicle's claims can command it right now."""
    return any(c.commands for c in vehicle.claims.values())


VIN1 = "5YJ3E1EA1KF000001"; VIN2 = "5YJ3E1EA1KF000002"


def master(settings=None, *providers, slaves=()):
    m = Mock(); m.settings = settings or {}; m.config = {"config": {"wiringMaxAmpsPerTWC": 32, "defaultVoltage": 240}}
    m.vehicleRegistry = VehicleRegistry({}); m.providerOrder = ProviderOrder(m)
    for p in providers: m.providerOrder.register(p)
    carapi = Mock(); carapi.enabled.return_value = True
    m.getHomeLatLon = lambda: [m.settings.get("homeLat", 10000), m.settings.get("homeLon", 10000)]
    m.getModuleByName = lambda n: carapi if n == "TeslaAPI" else None; m.getSlaveTWCs = lambda: list(slaves)
    m.getModulesByType = lambda t: []                                            # no RS-485 interface loaded
    m.busUp = lambda: False
    return m


def car(m, vin, home=True, plugged=True):
    v = m.vehicleRegistry.getOrCreate(vin, "OwnerAPI"); v.attach("TeslaAPI", SimpleNamespace(VIN=vin)); placeAt(m, v, HOME if home else AWAY)
    if plugged:
        v.observe("pluggedIn", True, "OwnerAPI")  # plugged in where it is
    return v


def provider(e):
    # The provider that would set this endpoint's rate ("" for none)
    candidates = e._candidates(); return candidates[0].name if candidates else ""
