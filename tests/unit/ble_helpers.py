import threading
import time
from TWCManager.Vehicle.Reconcile.Reconciler import VehicleReconciler
from TWCManager.Vehicle.Registry.VehicleRegistry import VehicleRegistry
from TWCManager.Vehicle.TeslaBLE import TeslaBLE
from unittest.mock import Mock, patch

VIN = "5YJ3E1EA1KF000001"


def make():
    reg = VehicleRegistry({})
    master = Mock()
    master.vehicleRegistry = reg
    master.settings = {"Vehicles": {VIN: {"privKey": "x"}}}
    master.settingsLock = threading.RLock()
    master.config = {
        "config": {"teslaControlPath": "/bin/true"},
        "vehicle": {"teslaBLE": {"enabled": True}},
    }
    with patch.object(TeslaBLE, "_start_dbus_session"), patch.object(
        TeslaBLE, "_cleanup_stale_pipe"
    ):
        ble = TeslaBLE(master)
    ble.sendPrivateKey = Mock(return_value=True)
    ble._ensure_pipe_closed = Mock()
    return ble, reg, master


def scanner(**kw):
    ble, reg, master = make()
    ble.isDockerCached = False
    # A BLE worker that runs only when a test drains or starts it
    master.reconciler = VehicleReconciler(master)
    # The readiness check found a powered adapter
    ble._scanBlocked, ble._scanCheckAt = None, time.time()
    return ble, reg, master
