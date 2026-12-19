# Shared real-heartbeat driver for Gen2 tests (Phase 3). Works on the masters
# that make() below and the reconciler setup()
# build: it stubs the modules the heartbeat touches, completes the config and
# gives the master a bytes TWCID. A beat is the serial loop's order around
# the control tick: the reply is received, the tick's pass runs, then the
# heartbeat is sent.
from unittest.mock import Mock

from TWCManager.TWCMaster import TWCMaster


def drive(master, slave, amps_actual, state=0x04, amps_max=0.0):
    return _beat(master, slave, state, amps_max, amps_actual, master.controlPass)


def tickThenBeat(m, s, state, maxA, actA):
    # BASE's observable order where the master has no tick (distribute ->
    # receive -> send), the tick's (receive -> controlPass -> send) after
    if hasattr(m, "controlPass"):
        return _beat(m, s, state, maxA, actA, m.controlPass)
    m.distributeEVSEPower()
    return _beat(m, s, state, maxA, actA, lambda: None)


def offersThenBeat(m, s, state, maxA, actA):
    # Offers only: a target the test set by hand is not redistributed
    return _beat(m, s, state, maxA, actA, lambda: m.controlPass(distribute=False))


def _beat(master, slave, state, amps_max, amps_actual, tick):
    config = master.config.setdefault("config", {})
    config.setdefault("fakeMaster", 1)
    config.setdefault("displayMilliseconds", False)
    slave.configConfig.setdefault("fakeMaster", 1)
    slave.configConfig.setdefault("displayMilliseconds", False)
    if not isinstance(master.TWCID, (bytes, bytearray)):
        master.TWCID = b"\x77\x77"
    stubs = getattr(master, "_driveStubs", None)
    if stubs is None:
        # A green policy: a stop for want of room holds startStopDelay
        policy = Mock()
        policy.policyIsGreen.return_value = True
        iface = Mock()
        stubs = {"Policy": policy, "Dummy": iface}
        master._driveStubs = stubs
        previous = master.getModuleByName

        def lookup(name):
            if name in stubs:
                return stubs[name]
            try:
                return previous(name)
            except Exception:
                return None

        master.getModuleByName = lookup
        master.getModulesByType = _withInterface(master.getModulesByType, iface)
    mx, ac = int(amps_max * 100), int(amps_actual * 100)
    slave.receive_slave_heartbeat(
        bytearray([state, mx >> 8, mx & 0xFF, ac >> 8, ac & 0xFF, 0, 0])
    )
    tick()
    slave.send_master_heartbeat()
    return stubs["Dummy"]


def _withInterface(previous, iface):
    def getModulesByType(kind):
        if kind == "Interface":
            return [{"name": "Dummy", "ref": iface, "type": "Interface"}]
        return previous(kind)

    return getModulesByType


def pureGen2(feed, config=None, slaves=2):
    # A pure-Gen2 install: no TeslaAPI module (TeslaAPI disabled), so no
    # car is listed; the slaves are charging and heard from
    cfg = dict(
        CONFIG,
        config=dict(
            CONFIG["config"],
            defaultVoltage=240,
            numberOfPhases=1,
            fakeMaster=1,
            displayMilliseconds=False,
            **(config or {})
        ),
    )
    m = TWCMaster(b"\x77\x77", cfg)
    m.queue_background_task = Mock()
    policy = Mock()
    policy.policyIsGreen.return_value = False
    iface = Mock()
    modules = {"Policy": policy}
    m.getModuleByName = lambda n: modules.get(n)
    m.registerModule({"name": "Dummy", "ref": iface, "type": "Interface"})
    m.getMaxAmpsToDivideAmongSlaves = lambda: feed
    for i in range(slaves):
        charging(m, actual=20.0, twcid=bytes([0x82, 0x44 + i]))
    return m


def charging(m, actual, twcid=b"\x82\x50"):
    s = m.newSlave(twcid, 80)
    s.heardFrom = True
    s.reportedState, s.reportedAmpsMax, s.reportedAmpsActual = 0x01, 32, actual
    return s


def beats(m, s, c, seconds, state, maxA, actual=0.0, step=10):
    # One heartbeat per step, the first one step from now
    for _ in range(int(seconds / step)):
        c.t += step
        drive(m, s, actual, state=state, amps_max=maxA)


VIN = "5YJ3E1EA1KF000001"


CONFIG = {
    "config": {
        "debugOutputToFile": False,
        "subtractChargerLoad": False,
        "treatGenerationAsGridDelivery": False,
        "wiringMaxAmpsAllTWCs": 80,
        "wiringMaxAmpsPerTWC": 32,
        "maxAmpsAllowedFromGrid": None,
        "minAmpsPerTWC": 6,
    }
}


def make(config=CONFIG):
    m = TWCMaster(b"\x77\x77", config)  # bytes, as the launcher passes it
    m.getModuleByName = Mock(return_value=None)
    s = m.newSlave(b"\x82\x44", 80)  # slaveTWCs is keyed by bytes
    return m, s
