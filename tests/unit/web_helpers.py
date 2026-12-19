import jinja2
import json
import threading
import time
import urllib.parse
from TWCManager.Control import Views
from TWCManager.Control.HTTPControl import canForgetVehicle
from TWCManager.Control.Views import pageFingerprint
from TWCManager.Vehicle.Reconcile.Desired import DesiredStore
from TWCManager.Vehicle.Reconcile.HeldLimits import HeldLimits
from TWCManager.Vehicle.Reconcile.Reconciler import VehicleReconciler
from TWCManager.Vehicle.Registry.VehicleRegistry import VehicleRegistry
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


def _handler(master):
    from TWCManager.Control.HTTPControl import CreateHTTPHandlerClass

    cls = CreateHTTPHandlerClass(master)
    with patch.object(BaseHTTPRequestHandler, "__init__", lambda *a, **k: None):
        return cls()


def _post(h, body):
    request = Mock()
    request.url = urllib.parse.urlparse("/api/sendTeslaAPICommand")
    request.post_data = json.dumps(body).encode()
    h.do_API_POST.__func__(request)
    return request


VIN = "5YJ3E1EA1KF000001"


THEME = Path(__file__).resolve().parents[2] / "lib/TWCManager/Control/themes/Default"


def env(master):
    e = jinja2.Environment(loader=jinja2.FileSystemLoader(str(THEME)), autoescape=True)
    e.globals.update(
        navbarItem=lambda *a: "",
        checkForUpdates=lambda: False,
        registry=master.vehicleRegistry,
        vehicles=master.vehicleRegistry.vehicles,
        canForget=lambda vin: canForgetVehicle(master, vin),
        fingerprint=lambda page, vin=None: pageFingerprint(master, page, vin),
        spendShown=lambda: Views.spendShown(master),
    )
    return e


def master():
    reg = VehicleRegistry({})
    v = reg.getOrCreate(VIN, "TWC")
    v.observe("name", "TestCar", "OwnerAPI")
    v.claim("TeslaBLE", True, "paired")
    reg.beginPlugSession("8244")
    m = SimpleNamespace(
        vehicleRegistry=reg,
        watch=None,
        watchBudget=Mock(tokens=lambda: 2.5),
        version="1.4.0",
        modules={},
        settingsLock=threading.RLock(),
        getModuleByName=lambda name: None,
        queue_background_task=lambda *a, **k: None,
        settings={
            "Vehicles": {VIN: {"chargeSessions": 3, "totalkWh": 12}},
            "VehicleGroups": {},
        },
    )
    m.heldLimits = HeldLimits(m)
    m.heldLimits.set(VIN, 90, 80)
    m.desired = DesiredStore()
    m.reconciler = VehicleReconciler(m)
    return m


def render(m, error="", groupError=""):
    return (
        env(m)
        .get_template("vehicles.html.j2")
        .render(
            master=m,
            url=SimpleNamespace(path="/vehicles", query=""),
            addVehicleError=error,
            addGroupError=groupError,
        )
    )


def spending(m, fleet=True, telemetry=False, clock=None):
    from TWCManager.Vehicle.FleetSpend import FleetSpend

    slot = SimpleNamespace(accessToken="tok" if fleet else "")
    mods = {"TeslaAPI": SimpleNamespace(fleetSlot=slot)}
    if telemetry:
        mods["FleetTelemetryMQTT"] = object()
    m.getModuleByName = mods.get
    m.fleetSpend = FleetSpend(
        clock=clock or (lambda: time.mktime((2026, 11, 16, 0, 0, 0, 0, 0, -1)))
    )
    return m.fleetSpend


def renderDetail(m, vin=VIN):
    return (
        env(m)
        .get_template("vehicleDetail.html.j2")
        .render(master=m, url=SimpleNamespace(path=f"/vehicleDetail/{vin}"))
    )
