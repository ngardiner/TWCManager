from TWCManager.EVSEController.Gen3TWCs import Gen3TWCs
from TWCManager.TWCMaster import TWCMaster
from TWCManager.Vehicle.Reconcile.Desired import AMPS
from tests.unit.gen2_helpers import CONFIG
from tests.unit.provider_helpers import fleet
from tests.unit.reconcile_helpers import placeAt
from types import SimpleNamespace
from unittest.mock import Mock, patch

VIN = "5YJ3E1EA1KF000001"
VIN2 = "5YJ3E1EA1KF000002"


def real(mode=1, gen3=False):
    config = dict(
        CONFIG,
        config=dict(
            CONFIG["config"], defaultVoltage=240, numberOfPhases=1, fakeMaster=1
        ),
    )
    if gen3:
        config["controller.Gen3TWCs"] = {
            "enabled": True,
            "devices": [{"ip": "10.0.0.1", "fuseAmps": 48, "phases": 1}],
        }
    m = TWCMaster("AB", config)
    m.settings["chargeRateControl"] = mode
    m.queue_background_task = Mock()
    carapi = Mock()
    carapi.enabled.return_value = True
    policy = Mock()
    policy.policyIsGreen.return_value = False
    modules = {"TeslaAPI": carapi, "Policy": policy}
    m.getModuleByName = lambda n: modules.get(n)
    m.providerOrder.register(fleet())
    newSlave = m.newSlave

    def heard(*args):  # the slaves these tests set by hand have replied
        s = newSlave(*args)
        s.heardFrom = True
        return s

    m.newSlave = heard
    if gen3:
        with patch.object(Gen3TWCs, "_start_server"):
            ctl = Gen3TWCs(m)
        ctl.setHouseWatts = Mock()
        modules["Gen3TWCs"] = ctl
        m.registerModule({"name": "Gen3TWCs", "ref": ctl, "type": "EVSEController"})
    return m


def budget(m, amps):
    m.getMaxAmpsToDivideAmongSlaves = lambda: amps


def car(m, vin, state):
    v = m.vehicleRegistry.getOrCreate(vin, "OwnerAPI")
    v.attach("TeslaAPI", SimpleNamespace(VIN=vin))
    placeAt(m, v)
    if state:
        v.observe("chargingState", state, "OwnerAPI")
    return v


def setAmps(m):
    # The distributor's amps desires (a lift is not a rate)
    return [
        {"vin": k, "amps": d.value}
        for k in m.desired.keys()
        for d in [m.desired.get(k, AMPS)]
        if d is not None and not d.lift
    ]
