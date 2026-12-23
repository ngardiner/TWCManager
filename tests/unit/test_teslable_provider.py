# tests/unit/test_teslable_provider.py
from unittest.mock import Mock

import pytest

from TWCManager.Vehicle.Providers import Capability as C
from TWCManager.Vehicle.Providers.Order import ProviderOrder
from TWCManager.Vehicle.Reconcile import Outcome as O
from tests.unit.ble_helpers import make, VIN


def test_provider_is_ready_for_claimed_vins():
    ble, reg, master = make()
    (p,) = ble.providers()
    v = reg.getOrCreate(VIN, "t")
    assert p.ready(v, C.SET_AMPS) is False
    ble._claimUnproven(v)
    assert p.ready(v, C.SET_AMPS) and p.ready(v, C.READ_CHARGE)
    v.dropClaim("TeslaBLE")
    assert p.ready(v, C.WAKE) is False
    assert p.ready(reg.beginPlugSession("8244"), C.SET_AMPS) is False


# (master.config, observed fields) -> ampsRange: from 1 A up to the car's maximum if
# below the pilot, else the wiring maximum (32 A when none is configured)
AMPS_RANGES = [
    ({"config": {"wiringMaxAmpsPerTWC": 48}}, {}, (1, 48)),
    # A car read under a 6 A pilot can still be lifted to the wiring max
    ({"config": {"wiringMaxAmpsPerTWC": 48}}, {"availableCurrent": 6}, (1, 48)),
    # At the pilot, the maximum is the charger's limit
    ({"config": {"wiringMaxAmpsPerTWC": 48}}, {"availableCurrent": 6, "chargeCurrentRequestMax": 6}, (1, 48)),
    # Below it, the car's own
    ({"config": {"wiringMaxAmpsPerTWC": 48}}, {"availableCurrent": 48, "chargeCurrentRequestMax": 16}, (1, 16)),
    ({}, {}, (1, 32)),
    ({"config": {}}, {}, (1, 32)),
    ({}, {"chargeCurrentRequestMax": 0}, (1, 32)),
]


@pytest.mark.parametrize("config, observed, want", AMPS_RANGES)
def test_amps_range_is_never_none_while_ready(config, observed, want):
    # A None range would read as "no local path" and let Fleet bill
    ble, reg, master = make()
    (p,) = ble.providers()
    v = reg.getOrCreate(VIN, "t")
    ble._claimUnproven(v)
    master.config = config
    for field, value in observed.items():
        v.observe(field, value, "TeslaBLE")
    assert p.ready(v, C.SET_AMPS) is True
    assert p.ampsRange(v) == want and p.covers(v, want[1])


def test_a_vehicle_rate_above_the_cars_maximum_still_reaches_it():
    # The car clamps a lift to its own maximum; the range only steers a
    # rate the local rule places
    ble, reg, master = make()
    (p,) = ble.providers()
    order = ProviderOrder(master)
    order.register(p)
    v = reg.getOrCreate(VIN, "t")
    ble._claimUnproven(v)
    master.config = {"config": {"config": {"wiringMaxAmpsPerTWC": 48}}}
    v.observe("availableCurrent", 48, "TeslaBLE")
    v.observe("chargeCurrentRequestMax", 32, "TeslaBLE")
    assert order.candidates(v, C.SET_AMPS, amps=48, localRule=False) == [p]
    assert order.candidates(v, C.SET_AMPS, amps=48) == []


def test_commands_call_the_module_by_vin():
    ble, reg, master = make()
    (p,) = ble.providers()
    ble.sendCommand = Mock(return_value="Command executed successfully")
    assert p.setAmps(VIN.lower(), 12.6).kind == O.DONE
    ble.sendCommand.assert_called_once_with(VIN, "charging-set-amps", 12)
    ble.sendCommand = Mock(return_value=None)
    assert p.wake(VIN) == O.Outcome(O.UNREACHABLE, "no reply")
    ble.sendCommand.assert_called_once_with(VIN, "wake")


def test_read_readiness_does_not_consult_command_policy():
    ble, reg, master = make()
    v = reg.getOrCreate(VIN, "t")
    ble._claimUnproven(v)
    master.getModuleByName = Mock(
        side_effect=AssertionError("must not look up a module")
    )
    (p,) = ble.providers()
    assert p.ready(v, C.READ_CHARGE) is True


def test_reads_order_at_the_local_tier():
    ble, reg, master = make()
    master.settings = {}
    o = ProviderOrder(master)
    for p in ble.providers():
        o.register(p)
    (p,) = o.ordered(C.READ_CHARGE)
    assert p.name == "TeslaBLE" and p.cost(C.READ_CHARGE) == C.LOCAL


def test_charge_state_reports_time_to_full_in_hours():
    # tesla-control's ChargeState carries minutes; every other source, and
    # the planner, read hours
    ble, reg, master = make()
    ble._fetch_state_json = lambda vin, kind: {
        "chargeState": {"minutesToFullCharge": 90}
    }
    assert ble.get_charge_state(VIN)["timeToFullCharge"] == 1.5


def test_a_ble_read_teaches_the_cars_maximum_it_keeps_on_an_idle_pilot():
    # The pilot and the car's request in one read are one report: 16 A
    # under 32 A is the car's own maximum, still its range at the idle 6 A
    from TWCManager.Vehicle import Presence

    ble, reg, master = make()
    (p,) = ble.providers()
    reg.onObserve = lambda *a: Presence.noteObservation(master, *a)
    v = reg.getOrCreate(VIN, "t")
    ble._claimUnproven(v)
    for pilot, most in [(32, 16), (6, 6)]:
        state = {"chargerPilotCurrent": pilot, "chargeCurrentRequestMax": most}
        ble._fetch_state_json = lambda vin, kind, s=state: {"chargeState": s}
        assert p.fetch(v, "availableCurrent")
    assert p.ampsRange(v) == (1, 16)
