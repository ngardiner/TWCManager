"""
A registry vehicle whose charge rate a vehicle provider sets, as a charging
endpoint. It reads only the registry's latest values and never calls a
provider: the distributor runs on the control tick, which must not wait on a
car, so a rate is desired state that the reconciler delivers.
"""

from typing import List, Tuple

from TWCManager.EVSEInstance.EVSEInstance import EVSEInstance
from TWCManager.Vehicle.Phases import carPhases
from TWCManager.Vehicle.Presence import asleep, pluggedHere, telemetryPlug
from TWCManager.Vehicle.Providers.Capability import SET_AMPS
from TWCManager.Vehicle.Providers.Provider import vehicleMaxAmps
from TWCManager.Vehicle.Reconcile.Desired import AMPS
from TWCManager.Vehicle.Reconcile.Belief import POWER_FLOWING_AMPS, known
from TWCManager.Vehicle.Registry.VehicleRegistry import isAnonKey


class VehicleEndpoint(EVSEInstance):
    # Tesla vehicles accept as low as 5 A (car-side minimum)
    MIN_AMPS = 5
    isLocal = False
    controllers = ["VehicleEndpoints"]

    def __init__(self, vehicle, order, master):
        self.vehicle = vehicle
        self.order = order
        self.master = master
        self.configConfig = master.config.get("config", {})

    @property
    def ID(self) -> str:
        return "Vehicle-%s" % self.vehicle.vin

    def _candidates(self):
        return self.order.candidates(self.vehicle, SET_AMPS)

    @property
    def isReadOnly(self) -> bool:
        # No provider can set this car's amps (an Owner-only token on a car
        # that needs signed commands, ble_only without BLE), so the
        # distributor must not budget power for it
        return not self._candidates()

    @property
    def wantsToCharge(self) -> bool:
        # "Stopped" is a paused session: the car takes power if offered, and a
        # start is allowed to wake it. Asleep after "Charging" it has finished
        state = self.vehicle.value("chargingState")
        return state in ("Charging", "Stopped") and not (
            state == "Charging" and asleep(self.vehicle) is True
        )

    @property
    def currentVoltage(self) -> list:
        """Per-phase voltage [A, B, C], as vehicleVoltage reads it."""
        return vehicleVoltage(self.vehicle, self.configConfig)

    @property
    def minPower(self) -> float:
        return self.convertAmpsToWatts(self.MIN_AMPS, self.currentVoltage)

    @property
    def maxPower(self) -> float:
        return self.convertAmpsToWatts(
            vehicleMaxAmps(self.vehicle, self.configConfig), self.currentVoltage
        )

    @property
    def currentVIN(self) -> str:
        return self.vehicle.vin

    @property
    def vehicleKey(self):
        return self.vehicle.key

    @property
    def occupied(self):
        if self.wantsToCharge or self.vehicle.value("pluggedIn") is True:
            return True
        return None

    def requestedAmps(self):
        # The car's own current request we believe (a read or our write)
        obs = known(self.vehicle, AMPS)
        return None if obs is None else obs.value

    def setTargetPower(self, watts: float) -> None:
        desired, key = self.master.desired, self.vehicle.key
        if not watts:
            # A stop is a stop command; vehicle amps are never 0. A pending
            # lift still goes
            d = desired.get(key, AMPS)
            if d is not None and not d.lift:
                desired.clearIf(key, AMPS, d.value)
            return
        amps = max(1, int(self.convertWattsToAmps(watts, self.currentVoltage)))
        # The reconciler sends it once; a newer reading that disagrees resends
        desired.set(key, AMPS, amps, "distributor")


def vehicleVoltage(vehicle, configConfig, *, allowStalePhases=True) -> list:
    """Per-phase voltage [A, B, C] of what the car reports it draws on.

    Falls back to the configured default when the car reports an
    implausibly low value (< 90 V), as it does asleep or before its first
    charge-state read.
    Load accounting opts out of phase reports from before the last departure.
    """
    voltage = vehicle.value("voltage", 0) or 0
    if voltage < 90:
        voltage = configConfig.get("defaultVoltage", 240)
    phases = (
        carPhases(vehicle)
        or (vehicle.value("phases") if allowStalePhases else None)
        or configConfig.get("numberOfPhases", 1)
    )
    return [
        voltage,
        voltage if phases > 1 else 0,
        voltage if phases > 2 else 0,
    ]


def _unknownKey(key) -> bool:
    # A point that cannot name its car: no key, or an anonymous plug session
    return key is None or isAnonKey(key)


def _blindTWCs(master) -> Tuple[bool, bool]:
    """How far an unnamed car on a local charging point may reach.

    Returns (blind, unknown). A slave names its car when its vehicleKey is a
    VIN, so a stopped car does not hide the others. unknown is True when
    some slave's key is None or anonymous; blind when such a slave reports a
    plug or draws power, when an occupied Gen3 can't name its car, or when a
    Gen2 link is open with no slave linked. A failed scan fails closed.
    """
    blind = False
    unknown = False
    try:
        slaves = master.getSlaveTWCs()
        if not slaves and master.busUp():
            blind = unknown = True
        for slave in slaves:
            if not _unknownKey(getattr(slave, "vehicleKey", None)):
                continue
            unknown = True
            if (
                slave.reportedState != 0x00
                or slave.reportedAmpsActual >= POWER_FLOWING_AMPS
            ):
                blind = True
        gen3 = master.getModuleByName("Gen3TWCs")
        if gen3 is not None:
            for unit in gen3.devices():
                if unit.occupied is True and _unknownKey(unit.vehicleKey):
                    blind = True
    except Exception:
        return True, True
    return blind, unknown


def vehicleEndpoints(master) -> List[VehicleEndpoint]:
    """A VehicleEndpoint for each car plugged in here with a provider that
    can set its rate, whichever module knows it.

    While a charging point that can't name its car is plugged in or draws
    power, it might be serving any of them, so none is listed: an endpoint
    would get its own power share and rate commands. Likewise a car live
    telemetry says is plugged in is not listed while any point can't name
    its car, since a Gen2 idle at 00 may hide one. Dropping an endpoint
    strands nothing: stops go to master.stopCarsCharging by VIN.
    """
    blind, unknown = _blindTWCs(master)
    if blind:
        return []
    order = master.providerOrder
    return [
        VehicleEndpoint(v, order, master)
        for v in master.vehicleRegistry.vehicles()
        if not v.isAnonymous
        and pluggedHere(master, v)
        and order.candidates(v, SET_AMPS)
        and not (unknown and telemetryPlug(v))
    ]
