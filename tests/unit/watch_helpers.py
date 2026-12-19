from TWCManager.Policy.Policy import Policy
from TWCManager.Vehicle import Presence as P
from TWCManager.Vehicle.Watch import Watch
from TWCManager.Vehicle.WatchBudget import WatchBudget
from tests.unit.command_helpers import FleetCar, paid
from tests.unit.gen2_helpers import VIN
from tests.unit.reconcile_helpers import (
    HOME,
    attachFleet,
    gen2Slave,
    placeAt,
    runPending,
    setup,
)


def later(m, v, c, secs):
    # The cloud read dedupe runs on real time: age it with the test clock
    c.t += secs
    car = v.attachment("TeslaAPI")
    car.statusDeferral -= secs


def batteryPolicy(m):
    # A policy condition reading the Tesla API cars' battery level
    entry = dict(
        name="Low",
        match=["modules.TeslaAPI.minBatteryLevelAtHome"],
        condition=["lt"],
        value=[50],
    )
    m.config["policy"] = {"override": [entry]}
    policy, find = Policy(m), m.getModuleByName
    m.getModuleByName = lambda name: policy if name == "Policy" else find(name)


def chargingFleetCar(requests_mock, m, v, battery=True, **kw):
    car = FleetCar(requests_mock, state="online", charging="Charging", at=HOME, **kw)
    attachFleet(m, v, car)
    placeAt(m, v, HOME)
    if battery:
        batteryPolicy(m)
    # Frozen: no refill, so the routine floor is reached on schedule
    m.watchBudget = WatchBudget(3.0, clock=lambda: 1000.0)
    return car


def namedFleetCar(requests_mock, m, v, **kw):
    # Charging on a TWC that names it: the cloud read is paid, as only a
    # Fleet-only car's charge is polled for free instead
    car = chargingFleetCar(requests_mock, m, v, **kw)
    twcNames(m, v)
    v.observe("actualCurrent", 24, "Gen2TWC", seen=False)
    return car


def twcNames(m, v):
    m.vehicleRegistry.observeTwcVin("8244", VIN)
    gen2Slave(m, "8244", state=0x03)
    v.observe("pluggedIn", True, "Gen2TWC")


def passes(m, v, c, w, r, n, secs=300):
    for _ in range(n):
        later(m, v, c, secs)
        w.pass_()
        runPending(r.cloud)
        runPending(r.ble)


def northOfHome(m, v, km, at):
    # A fix km due north of home, made at at
    m.settings.update(homeLat=HOME[0], homeLon=HOME[1])
    v.observe(
        "lat", HOME[0] + km / (P._FT_PER_DEGREE / 3280.84), "TeslaMateVehicle", at=at
    )
    v.observe("lon", HOME[1], "TeslaMateVehicle", at=at)


def noScan(m):
    m.providerOrder.provider("TeslaBLE").module.canScan = lambda: False


def apiOnly(requests_mock, state="online", at=HOME):
    m, r, v, c = setup(here=False)
    car = FleetCar(requests_mock, state=state, at=at)
    attachFleet(m, v, car)
    return m, r, v, c, car


def readsAt(requests_mock, m, v, c, w, r, until, secs=60):
    # The times of the paid reads made, one pass each secs, to until
    out, start = [], c.t
    while c.t < until:
        n = paid(requests_mock)[0]
        later(m, v, c, secs)
        w.pass_()
        runPending(r.cloud)
        out += [c.t - start] * (paid(requests_mock)[0] - n)
    return out


def rise(m, w, c, before, after):
    # A step held for the next sample, 30 s on
    m.setConsumption("t", before)
    w.loadSample()
    m.setConsumption("t", after)
    w.loadSample()
    c.t += 30
    w.loadSample()


def start(requests_mock, at=HOME, state="online"):
    # A Fleet-only car, awake unless said, its first status check done; saved: the saves asked
    m, r, v, c, car = apiOnly(requests_mock, state=state, at=at)
    placeAt(m, v, at)
    w = Watch(m, clock=c)
    saved = []
    m.queue_background_task = lambda task, delay=0: saved.append(task)
    w.pass_()
    runPending(r.cloud)
    return m, r, v, c, w, saved, car
