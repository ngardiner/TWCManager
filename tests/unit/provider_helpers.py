from TWCManager.Vehicle.HomeAssistant import HomeAssistant
from TWCManager.Vehicle.Providers import Capability as C
from TWCManager.Vehicle.Providers.Provider import Provider
from TWCManager.Vehicle.Registry.VehicleRegistry import VehicleRegistry
from unittest.mock import Mock, patch


def make_ha(enabled=True):
    reg = VehicleRegistry({})
    master = Mock()
    master.vehicleRegistry = reg
    master.config = {
        "config": {},
        "vehicle": {
            "HomeAssistant": {
                "enabled": enabled,
                "url": "http://ha",
                "longLivedToken": "x" * 40,
            }
        },
    }
    with patch("TWCManager.Vehicle.HomeAssistant.requests.Session") as S:
        S.return_value.get.return_value = Mock(raise_for_status=Mock())
        with patch.object(HomeAssistant, "_discover_vehicles"):
            ha = HomeAssistant(master)
    return ha, reg


class P(Provider):
    def __init__(self, name, rank, local, caps, ready=True, amps=None, readTier=None):
        self.name, self.rank, self.local, self._caps, self._ready, self._amps = (
            name,
            rank,
            local,
            caps,
            ready,
            amps,
        )
        self.calls = []
        self.module = Mock()  # the debug page skips module-less (TWC) providers
        if readTier is not None:
            self._caps = dict(self._caps, **{C.READ_CHARGE: C.Cost(readTier)})

    def declarations(self):
        return self._caps

    def ready(self, vehicle, cap):
        return self._ready

    def ampsRange(self, vehicle):
        return self._amps

    def setAmps(self, vin, amps):
        self.calls.append(("setAmps", vin, amps))
        return self._result

    def wake(self, vin):
        self.calls.append(("wake", vin))
        return self._result

    _result = True


def twc(ready=True, amps=(6, 32)):
    return P("Gen2TWC", 0, True, {C.SET_AMPS: C.LOCAL}, ready, amps)


def ble(ready=True):
    b = P(
        "TeslaBLE",
        2,
        True,
        {C.SET_AMPS: C.LOCAL, C.WAKE: C.LOCAL},
        ready,
        (1, 32),
        readTier=0,
    )
    b.SUPPRESSED = {"api_only": C.ALL}
    return b  # the real provider's table; the others keep the locality rule


def owner():
    return P("OwnerAPI", 4, False, {}, readTier=1)


def fleet(ready=True):
    return P(
        "FleetAPI",
        5,
        False,
        {C.SET_AMPS: C.FLEET_COMMAND, C.WAKE: C.FLEET_WAKE},
        ready,
        (1, 32),
        readTier=2,
    )
