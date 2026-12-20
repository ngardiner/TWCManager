#! /usr/bin/python3

from TWCManager.EVSEInstance.Gen2TWC import Gen2TWC as TWCSlave
from TWCManager.EVSEInstance.ChargingPoint import groupEndpoints
from TWCManager.EVSEInstance.VehicleEndpoint import VehicleEndpoint, vehicleEndpoints
from TWCManager.TWCSlave import Offer, OfferContext
from collections import deque
from datetime import datetime, timedelta
import json
import logging
import os.path
import queue
from sys import modules
import threading
import time
import math
import random
import requests
import bisect
import itertools
from TWCManager.ChargeRules.Requests import ChargeRequests, PointFact
from TWCManager.Logging.LoggerFactory import LoggerFactory
from TWCManager.Vehicle.Registry.VehicleRegistry import VehicleRegistry, isAnonKey
from TWCManager.Vehicle.Providers.Order import ProviderOrder
from TWCManager.Vehicle.Providers.Gen2TWCProvider import Gen2TWCProvider
from TWCManager.Vehicle.Providers import Capability as C
from TWCManager.Vehicle.Reconcile.Desired import CHARGING, DesiredStore
from TWCManager.Vehicle.Reconcile.HeldLimits import HeldLimits
from TWCManager.Vehicle.Reconcile.Belief import POWER_FLOWING_AMPS, known
from TWCManager.Vehicle.Reconcile.Belief import newerReading, wouldCharge
from TWCManager.Vehicle.Reconcile.Rules import satisfied
from TWCManager.Vehicle.Reconcile.Reconciler import VehicleReconciler
from TWCManager.Vehicle.Reconcile.Targets import applyPolicyLimit, onArrival, targetsFor
from TWCManager.Vehicle.Reconcile.Targets import UNDECIDED
from TWCManager.Vehicle import Presence
from TWCManager.Vehicle.Watch import settingsOf
from TWCManager.Vehicle.FleetSpend import FleetSpend
from TWCManager.Vehicle.WatchBudget import WatchBudget

logger = LoggerFactory.get_logger("Master", "Master")


# A fresh install's settings, and the keys every loaded settings file gets
DEFAULT_SETTINGS = {
    "chargeNowAmps": 0,
    "chargeStopMode": "1",
    "chargeNowTimeEnd": 0,
    "homeLat": 10000,
    "homeLon": 10000,
    "hourResumeTrackGreenEnergy": -1,
    "kWhDelivered": 119,
    "nonScheduledAmpsMax": 0,
    "respondToSlaves": 1,
    "scheduledAmpsDaysBitmap": 0x7F,
    "scheduledAmpsEndHour": -1,
    "scheduledAmpsMax": 0,
    "scheduledAmpsStartHour": -1,
    "sendServerTime": 0,
}


def _carsAt(point) -> set:
    # The cars a point serves: the one it names, and any its TWC still holds
    return {point.vehicleKey, *(e.heldKey for e in point.localEndpoints)} - {None}


def _localAmps(point) -> list:
    return [
        getattr(e, "reportedAmpsActual", getattr(e, "currentAmps", 0))
        for e in point.localEndpoints
    ]


def _drawing(point) -> bool:
    # Current flows there now, by its TWC's report or else its car's state
    amps = _localAmps(point)
    if amps:
        return max(amps) >= POWER_FLOWING_AMPS
    states = [e.vehicle.value("chargingState") for e in point.vehicleEndpoints]
    return point.wantsToCharge and "Charging" in states


def _drawAmps(point) -> float:
    # The current there now, by its TWC's report or else its charging car's
    amps = _localAmps(point)
    if amps:
        return max(amps)
    cars = [e.vehicle for e in point.vehicleEndpoints]
    charging = [v for v in cars if v.value("chargingState") == "Charging"]
    return max((v.value("actualCurrent") or 0 for v in charging), default=0)


def _budgetsOf(point, budgets) -> set:
    # The names of the budgets the point draws from
    return budgets.keys() & {"all", *point.controllers}


def waterLevel(points, watts, floors=None) -> dict:
    # Each point at clamp(L, low, max) amps at its own voltage, L such that
    # the watts sum to watts, or all at maximum: one pass up the sorted
    # limits, the sum climbing at the slope of the points between theirs.
    # A point's low is its minimum, or its floor where that is higher
    floors = floors or {}
    low = {p: min(max(p.minPower, floors.get(p, 0)), p.maxPower) for p in points}
    span = {p: [p.convertWattsToAmps(w) for w in (low[p], p.maxPower)] for p in points}
    marks = sorted(
        (a, p.convertAmpsToWatts(sign))
        for p in points
        for a, sign in zip(span[p], (1, -1))
    )
    level, used, slope = marks[0][0], sum(low.values()), 0
    for amps, change in marks:
        if used + slope * (amps - level) >= watts:
            level += (watts - used) / slope if slope else 0
            break
        used, level, slope = used + slope * (amps - level), amps, slope + change
    return {
        p: p.convertAmpsToWatts(min(max(level, lo), hi)) for p, (lo, hi) in span.items()
    }


class TWCMaster:
    backgroundTasksQueue = queue.Queue()
    backgroundTasksCmds = {}
    backgroundTasksLock = threading.Lock()
    backgroundTasksDelayed = []
    # Tie-breaker for delayed tasks due at the same instant: entries never
    # fall through to comparing task dicts.
    _delaySeq = itertools.count()
    config = None
    consumptionValues = {}
    consumptionAmpsValues = {}
    generationValues = {}
    # What the house's draw leaves of maxAmpsAllowedFromGrid (the wiring's
    # amps when that is not set); None until first measured
    gridAllowanceAmps = None
    lastkWhMessage = time.time()
    lastkWhPoll = 0
    lastSaveFailed = 0
    lastTWCResponseMsg = None
    lastUpdateCheck = 0
    limitAmpsToDivideAmongSlaves = 0
    masterTWCID = ""
    maxAmpsToDivideAmongSlaves = 0
    modules = {}
    nextHistorySnap = 0
    # The current five-minute bucket's charger watts: (sum, samples)
    historyBucket = (0.0, 0)
    # Each car's charging point as the planner needs it (ChargeRules.PointFact)
    pointFacts = {}
    protocolVersion = 2
    releasedModules = []
    settings = dict(DEFAULT_SETTINGS)
    slaveHeartbeatData = bytearray(
        [0x01, 0x0F, 0xA0, 0x0F, 0xA0, 0x00, 0x00, 0x00, 0x00]
    )
    slaveTWCs = {}
    slaveTWCRoundRobin = []
    stopTimeout = datetime.max
    subtractChargerLoad = False
    treatGenerationAsGridDelivery = False
    TWCID = None
    updateVersion = False
    version = "1.4.1"

    # TWCs send a seemingly-random byte after their 2-byte TWC id in a number of
    # messages. I call this byte their "Sign" for lack of a better term. The byte
    # never changes unless the TWC is reset or power cycled. We use hard-coded
    # values for now because I don't know if there are any rules to what values can
    # be chosen. I picked 77 because it's easy to recognize when looking at logs.
    # These shouldn't need to be changed.
    masterSign = bytearray(b"\x77")
    slaveSign = bytearray(b"\x77")

    def __init__(self, TWCID, config):
        self.config = config
        self.TWCID = TWCID
        self.subtractChargerLoad = config["config"].get("subtractChargerLoad", False)
        self.treatGenerationAsGridDelivery = config["config"].get(
            "treatGenerationAsGridDelivery", False
        )
        # Instance-level mutable state (class-level definitions are defaults only)
        self.modules = {}
        self.consumptionValues, self.generationValues = {}, {}
        self.consumptionAmpsValues = {}
        self.slaveTWCRoundRobin = []
        self.slaveTWCs = {}
        # RS-485 messages from any thread, sent by the serial loop between
        # slave replies (sendRS485, flushRS485)
        self._outbox = deque()
        # Guards mutation of self.settings from non-serial threads; saves
        # serialise under it and write the file outside it. Lock order:
        # TeslaBLE._bleLock -> settingsLock -> registry/vehicle locks.
        # The serial thread takes it too (recordVehicleVIN), so nothing
        # under it may do I/O, on any thread. TeslaAPI.vehicleListLock ->
        # settingsLock too (a listing resolves legacy held limits): never take
        # vehicleListLock while holding settingsLock.
        self.settingsLock = threading.RLock()
        self.vehicleRegistry = VehicleRegistry(config)
        budget = settingsOf(config)["monthlyBudgetUSD"]
        self.watchBudget = WatchBudget(float(budget))
        self.fleetSpend = FleetSpend()
        # The launcher builds it after settings and modules load
        self.watch = None
        self.heldLimits = HeldLimits(self)
        self.chargeRequests = ChargeRequests(self)
        self.providerOrder = ProviderOrder(self)
        self.providerOrder.register(Gen2TWCProvider(self))
        self.vehicleRegistry.providerOrder = self.providerOrder
        self.vehicleRegistry.onObserve = lambda *a: Presence.noteObservation(self, *a)
        # Desired vehicle state, and the reconciler that converges cars on
        # it; all on the registry's time.time clock
        self.desired = DesiredStore()
        self.vehicleRegistry.removed = self._vehicleRemoved
        self.reconciler = VehicleReconciler(self)
        # The control tick's admission (the cars with room), the cars that
        # would charge, and each car's last steady reading:
        # (room, chargingState, draw, roomSince, steadySince)
        self.admission, self._willing, self._steady = frozenset(), set(), {}
        # The policy's charge limit: None while it sets none, UNDECIDED before
        # its first pass
        self.policyLimit = UNDECIDED
        # Start of the forgetting interval: the first expiry pass runs an
        # hour after startup, once providers have reclaimed their cars, so a
        # persisted car Fleet still lists is not expired and re-created.
        self.lastVehicleExpiry = time.time()
        self.settings = dict(DEFAULT_SETTINGS)
        self.advanceHistorySnap()
        if config["config"].get("maxAmpsAllowedFromGrid", None) is None:
            self.setLimitAmpsToDivideAmongSlaves(
                self.config["config"]["wiringMaxAmpsAllTWCs"]
            )

        # Register ourself as a module, allows lookups via the Module architecture
        self.registerModule({"name": "master", "ref": self, "type": "Master"})

    def addkWhDelivered(self, kWh):
        self.settings["kWhDelivered"] = self.settings.get("kWhDelivered", 0) + kWh

    def addSlaveTWC(self, slaveTWC):
        # Adds the Slave TWC to the Round Robin list
        return self.slaveTWCRoundRobin.append(slaveTWC)

    def advanceHistorySnap(self):
        try:
            futureSnap = datetime.now().astimezone() + timedelta(minutes=5)
            self.nextHistorySnap = futureSnap.replace(
                minute=math.floor(futureSnap.minute / 5) * 5, second=0, microsecond=0
            )
        except ValueError as e:
            logger.debug("Exception in advanceHistorySnap: " + str(e))

    def cancelStopCarsCharging(self, vin=None):
        # Drops a stop not yet delivered: the desire and any queued attempt.
        # A start is never cancelled. Returns how many desires were cleared
        cleared = 0
        for v in self._chargeTargets(vin, C.STOP_CHARGING):
            cleared += self.desired.clearIf(v.key, CHARGING, False)
            self.reconciler.cancel(v.key)
        return cleared

    def _chargeTargets(self, vin, capability):
        # A named car; for an anonymous point, a mode-1 start or
        # stop and a mode-3 start went unaddressed (Presence.candidates)
        targets = targetsFor(self, vin or None, capability)
        mode = int(self.settings.get("chargeStopMode", 1))
        if (
            len(targets) == 1
            and targets[0].isAnonymous
            and (mode == 1 or mode == 3 and capability == C.START_CHARGING)
        ):
            # The anonymous car itself has no candidate in these modes
            targets = Presence.candidates(self, capability)
        return targets

    def _wantCharging(self, vin, value):
        capability = C.START_CHARGING if value else C.STOP_CHARGING
        for v in self._chargeTargets(vin, capability):
            # The same value withdrawn earlier keeps its record inside the
            # 60 s gate, unless the car has reported since its last send
            rec = self.desired.record(v.key, CHARGING)
            keep = rec.lastSentAt > 0 and not newerReading(v, CHARGING, rec.lastSentAt)
            keep = keep and self.desired._clock() - rec.lastSentAt < 60
            self.desired.set(v.key, CHARGING, value, "distributor", keep=keep)

    def checkForUpdates(self):
        # This function is used by the Web UI and later on will be used by the console to detect TWCManager Updates
        # It runs a maximum of once per hour, and queries the current PyPi package version vs the current version
        # If they match, it returns false. If there's a different version available, we alert the user
        if time.time() > self.lastUpdateCheck + (60 * 60):
            self.lastUpdateCheck = time.time()

            # Fetch the JSON data from PyPi for our package
            url = "https://pypi.org/pypi/twcmanager/json"
            req = None
            pkgInfo = None

            try:
                req = requests.get(url)
                logger.log(logging.INFO8, "Requesting PyPi package info " + str(req))
                pkgInfo = json.loads(req.text)
            except requests.exceptions.RequestException:
                logger.info("Failed to fetch package details: " + url)
                if req:
                    logger.log(logging.INFO6, "Response: " + req.text)
                pass
            except json.decoder.JSONDecodeError:
                logger.info("Could not parse JSON result from " + url)
                logger.log(logging.INFO6, "Response: " + req.text)
                pass

            if pkgInfo and pkgInfo.get("info", {}).get("version", None):
                if pkgInfo["info"]["version"] != self.version:
                    # Versions don't match. Let's make sure the new one really is newer
                    current_arr = [int(v) for v in self.version.split(".")]
                    avail_arr = [int(v) for v in pkgInfo["info"]["version"].split(".")]
                    for i in range(max(len(current_arr), len(avail_arr))):
                        v1 = current_arr[i] if i < len(current_arr) else 0
                        v2 = avail_arr[i] if i < len(avail_arr) else 0

                        # If any element of current version in order from first to last is lower than available version,
                        # advertise newer version
                        if v1 < v2:
                            self.updateVersion = pkgInfo["info"]["version"]
                            break

                        # If current version is greater than available version, do not advertise newer version
                        if v1 > v2:
                            break

        return self.updateVersion

    def checkModuleCapability(self, type, capability):
        # For modules which advertise capabilities, scan all loaded modules of a certain type and
        # report on if any of those modules advertise the reported capability
        match = False

        for module in self.getModulesByType(type):
            if module["ref"].getCapabilities(capability):
                match = True

        return match

    def checkScheduledCharging(self):
        # Check if we're within the hours we must use scheduledAmpsMax instead
        # of nonScheduledAmpsMax
        blnUseScheduledAmps = 0
        ltNow = time.localtime()
        hourNow = ltNow.tm_hour + (ltNow.tm_min / 60)
        timeSettings = self.getScheduledAmpsTimeFlex()
        startHour = timeSettings[0]
        endHour = timeSettings[1]
        daysBitmap = timeSettings[2]

        if (
            self.getScheduledAmpsMax() > 0
            and startHour > -1
            and endHour > -1
            and daysBitmap > 0
        ):
            if startHour > endHour:
                # We have a time like 8am to 7am which we must interpret as the
                # 23-hour period after 8am or before 7am. Since this case always
                # crosses midnight, we only ensure that scheduledAmpsDaysBitmap
                # is set for the day the period starts on. For example, if
                # scheduledAmpsDaysBitmap says only schedule on Monday, 8am to
                # 7am, we apply scheduledAmpsMax from Monday at 8am to Monday at
                # 11:59pm, and on Tuesday at 12am to Tuesday at 6:59am.
                yesterday = ltNow.tm_wday - 1
                if yesterday < 0:
                    yesterday += 7
                if (hourNow >= startHour and (daysBitmap & (1 << ltNow.tm_wday))) or (
                    hourNow < endHour and (daysBitmap & (1 << yesterday))
                ):
                    blnUseScheduledAmps = 1
            else:
                # We have a time like 7am to 8am which we must interpret as the
                # 1-hour period between 7am and 8am.
                hourNow = ltNow.tm_hour + (ltNow.tm_min / 60)
                if (
                    hourNow >= startHour
                    and hourNow < endHour
                    and (daysBitmap & (1 << ltNow.tm_wday))
                ):
                    blnUseScheduledAmps = 1
        return blnUseScheduledAmps

    def checkVINEntitlement(self, subTWC):
        # When provided with the TWC that has had the VIN reported for a vehicle
        # we check the policy for charging and determine if it is allowed or not

        if not subTWC.currentVIN:
            # No VIN supplied. We can't make any decision other than allow
            return 1

        if str(self.settings.get("chargeAuthorizationMode", "1")) == "1":
            # In this mode, we allow all vehicles to charge unless they
            # are explicitly banned from charging
            if (
                subTWC.currentVIN
                in self.settings["VehicleGroups"]["Deny Charging"]["Members"]
            ):
                return 0
            else:
                return 1

        elif str(self.settings.get("chargeAuthorizationMode", "1")) == "2":
            # In this mode, vehicles may only charge if they are listed
            # in the Allowed VINs list
            if (
                subTWC.currentVIN
                in self.settings["VehicleGroups"]["Allow Charging"]["Members"]
            ):
                return 1
            else:
                return 0

    def convertAmpsToWatts(self, amps):
        voltage, phases = self.getVoltageMeasurement()
        return phases * voltage * amps

    def convertWattsToAmps(self, watts):
        voltage, phases = self.getVoltageMeasurement()
        return watts / (phases * voltage)

    def countSlaveTWC(self):
        return int(len(self.slaveTWCRoundRobin))

    @staticmethod
    def _taskKey(task):
        # Per cmd; a TWC's VIN query dedupes per TWC
        if task["cmd"] == "getVehicleVIN":
            return (task["cmd"], bytes(task.get("slaveTWC") or b""))
        return task["cmd"]

    def doneBackgroundTask(self, task):
        # Delete task['cmd'] from backgroundTasksCmds such that
        # queue_background_task() can queue another task['cmd'] in the future.
        if "cmd" in task:
            del self.backgroundTasksCmds[self._taskKey(task)]

        # task_done() must be called to let the queue know the task is finished.
        # backgroundTasksQueue.join() can then be used to block until all tasks
        # in the queue are done.
        self.backgroundTasksQueue.task_done()

    def getBackgroundTask(self):
        result = None

        while result is None:
            # Insert any delayed tasks. Taken under the tasks lock (the serial
            # thread adds to the list) and queued after it is released:
            # queue_background_task takes it too.
            due = []
            self.getBackgroundTasksLock()
            try:
                while (
                    self.backgroundTasksDelayed
                    and self.backgroundTasksDelayed[0][0] <= datetime.now()
                ):
                    due.append(self.backgroundTasksDelayed.pop(0)[-1])
            finally:
                self.releaseBackgroundTasksLock()
            for task in due:
                self.queue_background_task(task)

            # Get the next task
            try:
                result = self.backgroundTasksQueue.get(timeout=30)
            except queue.Empty:
                continue

        return result

    def getBackgroundTasksLock(self):
        self.backgroundTasksLock.acquire()

    def getConsumptionOffset(self):
        # Start by reading the offset value from config, if it exists
        # This is a legacy value but it doesn't hurt to keep it
        offset = self.convertAmpsToWatts(
            self.config["config"].get("greenEnergyAmpsOffset", 0)
        )

        # Iterate through the offsets listed in settings
        for offsetName in self.settings.get("consumptionOffset", {}).keys():
            if self.settings["consumptionOffset"][offsetName]["unit"] == "W":
                offset += self.settings["consumptionOffset"][offsetName]["value"]
            else:
                offset += self.convertAmpsToWatts(
                    self.settings["consumptionOffset"][offsetName]["value"]
                )
        return offset

    def getMasterTWCID(self):
        # This is called when TWCManager is in Slave mode, to track the
        # master's TWCID
        return self.masterTWCID

    def getkWhDelivered(self):
        return self.settings["kWhDelivered"]

    def getMaxAmpsToDivideAmongSlaves(self):
        if self.maxAmpsToDivideAmongSlaves > self.limitAmpsToDivideAmongSlaves:
            amps = self.limitAmpsToDivideAmongSlaves
        else:
            amps = max(self.maxAmpsToDivideAmongSlaves, 0)
        # Held cars get their rate whatever the policy offers, within the
        # wiring and the grid allowance. The limit cannot cap them: a green
        # policy lifts it to the wiring, as it offers surplus alone
        held = self.convertWattsToAmps(self.chargeRequests.heldWatts())
        caps = (self.config["config"]["wiringMaxAmpsAllTWCs"], self.gridAllowanceAmps)
        return max(amps, min(held, *(c for c in caps if c is not None)))

    def getModuleByName(self, name):
        module = self.modules.get(name)
        if not module:
            return None

        ref = module.get("ref")

        enabled_fn = getattr(ref, "enabled", None)

        if callable(enabled_fn):
            if not enabled_fn():
                return None

        # If no enabled() method, assume module is usable
        return ref

    def pollEMS(self):
        # Poll all loaded EMS modules for consumption and generation values
        for module in self.getModulesByType("EMS"):
            self.setConsumption(module["name"], module["ref"].getConsumption())
            if hasattr(module["ref"], "getConsumptionAmps"):
                self.setConsumptionAmps(
                    module["name"], module["ref"].getConsumptionAmps()
                )
            self.setGeneration(module["name"], module["ref"].getGeneration())
        # The watch reads what was just polled; its fault costs nothing else
        try:
            if self.watch:
                self.watch.loadSample()
        except Exception as e:
            logger.warning("Watch load sample raised %s", type(e).__name__)

    def updateChargeAtHome(self):
        # checkCharge, on a power start: every car at home may be the one
        # drawing, the car its TWC names included
        for v in self.vehicleRegistry.vehicles() if self.watch else ():
            if Presence.presence(self, v) == Presence.HOME:
                self.watch.readNow(v.vin, "power start")

    def getModulesByType(self, type):
        matched = []
        for module in self.modules:
            modinfo = self.modules[module]
            if modinfo["type"] == type:
                matched.append({"name": module, "ref": modinfo["ref"]})
        return matched

    def chargingPoints(self) -> list:
        # Every endpoint, grouped by the car it serves. A slave that has not
        # replied yet reports nothing (00, 0 A), so it is offered nothing
        gen3 = self.getModuleByName("Gen3TWCs")
        endpoints = (
            [s for s in self.getSlaveTWCs() if s.heardFrom]
            + vehicleEndpoints(self)
            + (gen3.allEVSEs if gen3 else [])
        )
        return groupEndpoints(self, endpoints)

    def _budgets(self) -> dict:
        # Watts each group of endpoints may draw in all: the wiring for the
        # Gen2 slaves, the fuses for the Gen3 units; each car limits itself.
        # The wiring's amps convert at the voltage the TWCs measure, as the
        # policy's amps do, so the two caps never disagree
        cfg = self.config["config"]
        budgets = {
            "Gen2TWCs": self.convertAmpsToWatts(cfg.get("wiringMaxAmpsAllTWCs", 6)),
            "VehicleEndpoints": float("inf"),
        }
        gen3 = self.getModuleByName("Gen3TWCs")
        if gen3 is not None:
            budgets["Gen3TWCs"] = gen3.maxPower
        return budgets

    def controlPass(self, now=None, distribute=True) -> None:
        """The control tick's pass (ControlTick, fakeMaster 1 only), for
        every install: Gen2, Gen3 and vehicle-only alike. With no charging
        endpoint the distributor finds nothing to do.
        """
        now = time.time() if now is None else now
        points = self.distributeEVSEPower() if distribute else self.chargingPoints()
        # chargeStopMode 2 silences the heartbeat, and with it the replies:
        # the offers hold, no stop is cancelled and no gate runs
        if (
            self.settings.get("respondToSlaves", 1) == 0
            and self.settings.get("respondToSlavesExpiry", now) > now
        ):
            return
        ctx = OfferContext(
            self.getMaxAmpsToDivideAmongSlaves(),
            self.num_cars_charging_now(),
            int(self.settings.get("chargeRateControl", 1)),
            self.getTotalAmpsInUse(),
            {
                bytes(e.TWCID): p.confirmed()
                for p in points
                for e in p.localEndpoints
                if hasattr(e, "pointAmps")
            },
        )
        for slave in self.getSlaveTWCs():
            if not slave.heardFrom:
                # Not heard from yet: no offer, so its heartbeat says nothing
                continue
            slave.offer = slave.offerFor(slave.pointAmps, ctx, now)
            key = slave.vehicleKey
            if key is not None and slave.offer.amps > 0:
                # Power is on offer: a stop not yet delivered is moot
                self.cancelStopCarsCharging(key)
            if slave.chargeGate(key):
                self.startCarsCharging(key)
        for point in points:
            self._followAdmission(_carsAt(point), point, now)
        # A car on no point with room on what is left is started; once it
        # draws, its point is allocated like any other
        placed = set().union(*map(_carsAt, points))
        self._followAdmission(self.admission - placed, None, now)
        # A car no point serves has gone: it comes back with no hold or cut
        self._cut &= placed
        for key in self._steady.keys() - placed - self.admission:
            del self._steady[key]

    def _followAdmission(self, keys, point, now) -> None:
        # Wanted charging follows admission. Each change waits until the
        # car's room, state and draw have held steady for startStopDelay:
        # the EMS may read low once, a cut mid-negotiation could strand a
        # car, and power at the edge must not toggle a command each pass.
        # A fixed policy has no such noise, so it waits for nothing. Only a
        # first start, or a start at a Gen2 (whose offer drops our stop),
        # goes at once. At a Gen2 only protocol 2 stops, and only a draw
        # over 4 A; a car ramping or finishing is left alone. An anonymous
        # car is left to its Gen2, as anywhere else it would fan out.
        policy = self.getModuleByName("Policy")
        green = policy is None or policy.policyIsGreen()
        delaySecs = self.config["config"].get("startStopDelay", 60) if green else -1
        ends = getattr(point, "localEndpoints", ())
        gen2 = [e for e in ends if hasattr(e, "pointAmps")]
        drawing = point is not None and _drawing(point)
        for v in filter(None, map(self.vehicleRegistry.get, keys)):
            if not (v.vin or gen2):
                continue
            # The car's own readings, the same at each point it may be on
            room = v.key in self.admission
            state, draw = v.value("chargingState"), v.value("actualCurrent") or 0
            wasRoom, wasState, wasDraw, roomSince, steadySince = self._steady.get(
                v.key, (None, None, 0, now, now)
            )
            if (wasRoom, wasState) != (room, state) or abs(wasDraw - draw) > 0.8:
                roomSince = roomSince if wasRoom == room else now
                steadySince = now
                self._steady[v.key] = (room, state, draw, roomSince, steadySince)
            settled = now - steadySince > delaySecs
            if room and now - roomSince > delaySecs:
                # Its cut ends on room alone: a draw at the minimum may wander
                self._cut -= {v.key}
            want = getattr(self.desired.get(v.key, CHARGING), "value", None)
            if (
                room
                and v.key in self._willing
                and (want is None or (want is False and settled))
            ):
                if not satisfied(CHARGING, True, known(v, CHARGING, True)):
                    self.cancelStopCarsCharging(v.key)
                    self._wantCharging(v.key, True)
            elif (
                not room
                and drawing
                and all(
                    e.protocolVersion == 2 and e.reportedAmpsActual > 4 for e in gen2
                )
            ):
                # Each pass: in mode 1 a stop that has not taken lowers the
                # limit. Until then the stop waits, and one undelivered is moot
                sent = self.desired.record(v.key, CHARGING).lastSentAt
                if settled:
                    self.stopCarsCharging(v.key)
                elif want is not False or sent < self.desired.get(v.key, CHARGING).at:
                    self.cancelStopCarsCharging(v.key)

    def withdrawOffers(self) -> None:
        # The control pass keeps failing, so stop offering power: a Gen2 TWC
        # gets a 0 offer (its idle minimum) and a Gen3 unit a 0 target. A car
        # that carries its own rate keeps its last commanded rate; only the
        # AMPS desire is cleared. Slaves first, so a failing chargingPoints()
        # cannot leave them on a stale offer. Nor is a car woken or started
        self.admission = frozenset()
        for slave in self.getSlaveTWCs():
            if slave.heardFrom:
                slave.offer = Offer(0, 0)
        for point in self.chargingPoints():
            if not point.isReadOnly:
                point.setTargetPower(0)

    def distributeEVSEPower(self) -> list:
        """Watt-based power distribution across charging points.

        The one distributor for every install. It allocates per charging
        point: a TWC and the car it serves are one point, budgeted once.
        Points are admitted while their minimums fit (_admit), then the
        admitted share the power at one water level.
        After this method runs:
        - Gen2TWC.pointAmps is set; controlPass makes the offer from it and
          the RS485 heartbeat sends that. ChargingPoint splits the rate by
          chargeRateControl and owns the car's amps. A slave not yet heard
          from is no endpoint (chargingPoints) and gets no target.
        - Each Gen3 unit's own target is handed to Gen3TWCs.setUnitTarget.
        - A car on no TWC has desired amps (VehicleEndpoint.setTargetPower).

        Returns the charging points it built.
        """
        try:
            points = self.chargingPoints()
            seated, held, shared, budgets, floors = self._admit(points)
            # The seated points share what the held ones leave at one water
            # level. Where a budget would be exceeded, its points share it
            # alone, the rest what remains. Minimums held past a budget leave
            # it below zero, which only its own seated points can exceed
            given = dict(held)
            while seated:
                share = waterLevel(seated, shared["all"], floors)
                spent = {
                    b: sum(w for p, w in share.items() if b in _budgetsOf(p, shared))
                    for b in shared
                }
                over = next((b for b in shared if spent[b] > max(shared[b], 0)), None)
                group = seated
                if over:
                    group = [p for p in seated if over in _budgetsOf(p, shared)]
                    share = waterLevel(group, shared[over], floors)
                for p in group:
                    given[p] = share[p]
                    for budget in _budgetsOf(p, shared):
                        shared[budget] -= share[p]
                seated = [p for p in seated if p not in group]
            # A car comes up to a new share at once, but another comes down
            # to its own only as it ramps: each point gets no more than what
            # the others' shares, or their draws where higher, leave in each
            # budget they share, and never less than its minimum
            taken = {
                p: max(given.get(p, 0), self.convertAmpsToWatts(_drawAmps(p)))
                for p in points
                if not p.isReadOnly
            }
            for p, watts in list(given.items()):
                for budget in _budgetsOf(p, budgets):
                    others = sum(
                        w
                        for q, w in taken.items()
                        if q is not p and budget in _budgetsOf(q, budgets)
                    )
                    # A held point may get less than its hold for a pass;
                    # its rate is replanned to make that up
                    watts = min(watts, max(budgets[budget] - others, p.minPower))
                given[p] = watts
            # Points neither admitted nor held get a target of 0. For an idle Gen2 TWC that
            # 0 goes out as its hardware minimum (the TWC treats an offer of 0
            # as its minimum), which it needs to see a car plug in. The
            # minimum is deliberately never counted against or gated on any
            # budget: the configured limits are already derated, and the next
            # cycle rebalances.
            offers = [(p, given.get(p, 0)) for p in points if not p.isReadOnly]
            for point, watts in offers:
                point.setTargetPower(watts)
            self.pointFacts = {
                k: PointFact(
                    p.maxPower, p.minPower, frozenset(_budgetsOf(p, budgets) - {"all"})
                )
                for p, _ in offers
                for k in _carsAt(p)
            }
        except Exception:
            # Nothing is woken or started on an admission not acted on
            self.admission = frozenset()
            raise
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                "distributeEVSEPower: %d W over %s",
                budgets["all"],
                ", ".join("%s=%d W" % (p.ID, watts) for p, watts in offers)
                or "no points",
            )
        return points

    def _admit(self, points) -> tuple:
        # Points that want power come first, and among those the ones already
        # drawing, so a charging car keeps its seat and admission does not
        # flap; ties keep point order. Each is admitted while its minimum
        # fits every budget it draws from: seated if it wants power, else on
        # standby, its minimum kept as the room a start would find. A point
        # whose car was cut goes on standby, held at its minimum. A drawing
        # point that does not fit is held at its minimum too, unless it is a
        # Gen2, while the start and stop delay decides whether the want of
        # room lasts.
        # A point with held cars needs their rate, its floor, and goes first.
        # Where the floors on a budget exceed it, the cars are behind: each
        # floor's part above its minimum shrinks in proportion until they fit,
        # so every held car keeps charging.
        # Returns the seated, the held (each at its minimum or floor, in
        # watts), what the budgets leave the seated to share, the budgets,
        # and the floors.
        # The policy's amps convert at the voltage the TWCs measure, as they
        # convert back
        available = self.convertAmpsToWatts(self.getMaxAmpsToDivideAmongSlaves())
        budgets = dict(self._budgets(), all=available)
        cars = self.vehicleRegistry.vehicles()
        willing = {v.key for v in cars if v.vin and wouldCharge(self, v)}
        self._willing = willing
        left, shared, seated, standby, held = dict(budgets), dict(budgets), [], [], {}
        holds = self.chargeRequests.holds
        floors = {
            p: min(max(p.minPower, sum(holds[k].watts for k in ks)), p.maxPower)
            for p in points
            if not p.isReadOnly and (ks := _carsAt(p) & holds.keys())
        }
        for budget, watts in budgets.items():
            on = [p for p in floors if budget in _budgetsOf(p, budgets)]
            above = sum(floors[p] - p.minPower for p in on)
            spare = watts - sum(p.minPower for p in on)
            if above > max(spare, 0):
                scale = max(spare, 0) / above
                for p in on:
                    floors[p] = p.minPower + (floors[p] - p.minPower) * scale

        def wanted(p):
            return p.wantsToCharge or _carsAt(p) & willing

        def hold(p, need):
            # At its minimum, which the seated do not share
            held[p] = need
            for budget in _budgetsOf(p, shared):
                shared[budget] -= need

        for p in sorted(
            points, key=lambda p: (p not in floors, not wanted(p), not _drawing(p))
        ):
            if p.isReadOnly:
                continue
            need = floors.get(p, p.minPower)
            if p.maxPower < need <= left["all"] and wanted(p):
                self._noteRefusedPoint(p, left["all"])
            elif need <= p.maxPower and all(
                # Allow for rounding: held floors that just fit came to the
                # supply as watts, then amps, then watts again
                need <= left[b] + 1e-6
                for b in _budgetsOf(p, left)
            ):
                # One cut to its minimum stays there until room has held, or
                # power at the edge would re-rate it each pass
                cut = _carsAt(p) & self._cut
                if cut:
                    hold(p, need)
                if wanted(p) and not cut:
                    seated.append(p)
                else:
                    standby.append(p)
                for budget in _budgetsOf(p, left):
                    left[budget] -= need
            elif need <= p.maxPower and _drawing(p) and "Gen2TWCs" not in p.controllers:
                # A Gen2's 0 offer is its minimum already. An anonymous car is
                # never stopped, so never held back
                hold(p, need)
                self._cut |= {k for k in _carsAt(p) if not isAnonKey(k)}
                for budget in _budgetsOf(p, left):
                    left[budget] -= need
        admission = set().union(*map(_carsAt, standby + seated))
        if left["all"] >= self.convertAmpsToWatts(VehicleEndpoint.MIN_AMPS):
            # A car on no point of ours may start on what is left
            admission |= {v.key for v in cars}.difference(*map(_carsAt, points))
        self.admission = frozenset(admission)
        return seated, held, shared, budgets, floors

    # The cars cut to their minimum for want of room, swapped whole
    _cut = frozenset()

    # When each refused point was last logged
    _refusedPointLogged = {}

    def _noteRefusedPoint(self, point, available: float) -> None:
        # Power was there for the point's minimum, but its own members' limits
        # left it nothing. With a plugged, named car that is a missed charge,
        # so it is said at INFO, at most hourly per point.
        now = time.time()
        vins = [
            e.vehicleKey
            for e in point.endpoints
            if e.vehicleKey and not isAnonKey(e.vehicleKey)
        ]
        if not vins or not any(e.occupied is True for e in point.endpoints):
            return
        if now - self._refusedPointLogged.get(point.ID, 0) < 3600:
            return
        self._refusedPointLogged[point.ID] = now
        logger.info(
            "%s: %s is plugged in, but its limits leave it none of %d W",
            point.ID,
            vins[0],
            available,
        )

    def getInterfaceModule(self):
        return self.getModulesByType("Interface")[0]["ref"]

    def busUp(self):
        bus = self.getModulesByType("Interface")
        return bool(bus) and getattr(bus[0]["ref"], "connected", True)

    def sendRS485(self, msg):
        # Any thread: a write in the middle of a slave's reply corrupts both
        self._outbox.append(msg)

    def flushRS485(self):
        # Serial thread only. A closed link drops them: sent late, a stop could
        # reach a car that should be charging by then
        if not self.busUp():
            if self._outbox:
                logger.info(
                    "Dropped %d RS-485 messages: the link is closed", len(self._outbox)
                )
                self._outbox.clear()
            return 0
        sent = 0
        while self._outbox:
            self.getInterfaceModule().send(self._outbox.popleft())
            sent += 1
        return sent

    def getScheduledAmpsDaysBitmap(self):
        return self.settings.get("scheduledAmpsDaysBitmap", 0x7F)

    def getScheduledAmpsBatterySize(self):
        return self.settings.get("scheduledAmpsBatterySize", 100)

    def getScheduledAmpsMax(self):
        schedamps = int(self.settings.get("scheduledAmpsMax", 0))
        if schedamps > 0:
            return schedamps
        else:
            return 0

    def getScheduledAmpsStartHour(self):
        return int(self.settings.get("scheduledAmpsStartHour", -1))

    def getScheduledAmpsTimeFlex(self):
        startHour = self.getScheduledAmpsStartHour()
        days = self.getScheduledAmpsDaysBitmap()
        if (
            startHour >= 0
            and self.getScheduledAmpsFlexStart()
            and self.countSlaveTWC() == 1
        ):
            # Try to charge at the end of the scheduled time
            slave = next(iter(self.slaveTWCs.values()))
            vehicle = slave.getLastVehicle()
            if vehicle != None:
                amps = self.getScheduledAmpsMax()
                watts = self.convertAmpsToWatts(amps) * self.getRealPowerFactor(amps)
                hoursForFullCharge = self.getScheduledAmpsBatterySize() / (watts / 1000)
                # The level the car will actually stop at under Scheduled
                # Charging, which the policy may cap below the car's own limit.
                targetLimit = self.getFlexChargeLimit(vehicle)
                realChargeFactor = (
                    targetLimit - vehicle.value("batteryLevel", 10000)
                ) / 100
                # calculating startHour with a max Battery size - so it starts charging and then it has the time
                startHour = round(
                    self.getScheduledAmpsEndHour()
                    - (hoursForFullCharge * realChargeFactor),
                    2,
                )
                # Always starting a quarter of a hour earlier
                startHour -= 0.25
                # adding half an hour if battery should be charged over 98%
                if targetLimit >= 98:
                    startHour -= 0.5
                if startHour < 0:
                    startHour = startHour + 24
                # if startHour is smaller than the intial startHour, then it should begin beginn charging a day later
                # (if starting usually at 9pm and it calculates to start at 4am - it's already the next day)
                if startHour < self.getScheduledAmpsDaysBitmap():
                    days = self.rotl(days, 7)
        return (startHour, self.getScheduledAmpsEndHour(), days)

    def getFlexChargeLimit(self, vehicle):
        # The charge level flex start should aim for. The car's current limit
        # is not necessarily what the Scheduled Charging policy will apply: if
        # that policy sets a charge_limit (e.g. config.scheduledLimit = 50),
        # the car stops there regardless of its own limit. Sizing the flex
        # window off the car's limit instead would start charging far too
        # early and cause the policy to flap. Prefer the policy's limit when
        # it has a usable one; otherwise fall back to the car's.
        carLimit = vehicle.value("chargeLimit", -1)
        policy = self.getModuleByName("Policy")
        if policy is not None:
            scheduled = policy.getPolicyByName("Scheduled Charging")
            if scheduled is not None and "charge_limit" in scheduled:
                policyLimit = policy.policyValue(scheduled["charge_limit"])
                # enforcePolicy only applies a limit in the 50-100 range; match
                # that so an unset (-1) or out-of-range value keeps the car's.
                try:
                    if 50 <= policyLimit <= 100:
                        return policyLimit
                except TypeError:
                    pass
        return carLimit

    def getScheduledAmpsEndHour(self):
        return self.settings.get("scheduledAmpsEndHour", -1)

    def getScheduledAmpsFlexStart(self):
        return int(self.settings.get("scheduledAmpsFlexStart", False))

    def getSlaveLifetimekWh(self):
        # This function is called from a Scheduled Task
        # If it's been at least 1 minute, then query all known Slave TWCs
        # to determine their lifetime kWh and per-phase voltages
        now = time.time()
        if now >= self.lastkWhPoll + 60:
            for slaveTWC in self.getSlaveTWCs():
                self.sendRS485(
                    bytearray(b"\xfb\xeb")
                    + self.TWCID
                    + slaveTWC.TWCID
                    + bytearray(b"\x00\x00\x00\x00\x00\x00\x00\x00")
                )
            self.lastkWhPoll = now

    def getSlaveSign(self):
        return self.slaveSign

    def getStatus(self):
        chargerLoad = float(self.getChargerLoad())
        data = {
            "carsCharging": self.num_cars_charging_now(),
            "chargerLoadWatts": "%.2f" % chargerLoad,
            "chargerLoadAmps": ("%.2f" % self.convertWattsToAmps(chargerLoad),),
            "currentPolicy": str(self.getModuleByName("Policy").active_policy),
            "maxAmpsToDivideAmongSlaves": "%.2f"
            % float(self.getMaxAmpsToDivideAmongSlaves()),
        }
        if self.settings.get("sendServerTime", "0") == 1:
            data["currentServerTime"] = datetime.now().strftime(
                "%Y-%m-%d, %H:%M&nbsp;|&nbsp;"
            )
        consumption = float(self.getConsumption())
        if consumption:
            data["consumptionAmps"] = ("%.2f" % self.convertWattsToAmps(consumption),)
            data["consumptionWatts"] = "%.2f" % consumption
        else:
            data["consumptionAmps"] = "%.2f" % 0
            data["consumptionWatts"] = "%.2f" % 0
        generation = float(self.getGeneration())
        if generation:
            data["generationAmps"] = ("%.2f" % self.convertWattsToAmps(generation),)
            data["generationWatts"] = "%.2f" % generation
        else:
            data["generationAmps"] = "%.2f" % 0
            data["generationWatts"] = "%.2f" % 0
        if self.getModuleByName("Policy").policyIsGreen():
            data["isGreenPolicy"] = "Yes"
        else:
            data["isGreenPolicy"] = "No"

        data["scheduledChargingStartHour"] = self.getScheduledAmpsStartHour()
        data["scheduledChargingFlexStart"] = self.getScheduledAmpsTimeFlex()[0]
        data["scheduledChargingEndHour"] = self.getScheduledAmpsEndHour()
        scheduledChargingDays = self.getScheduledAmpsDaysBitmap()
        scheduledFlexTime = self.getScheduledAmpsTimeFlex()

        data["ScheduledCharging"] = {
            "enabled": data["scheduledChargingStartHour"] >= 0
            and data["scheduledChargingEndHour"] >= 0
            and scheduledChargingDays > 0
            and self.getScheduledAmpsMax() > 0,
            "amps": self.getScheduledAmpsMax(),
            "startingMinute": (
                int(data["scheduledChargingStartHour"] * 60)
                if data["scheduledChargingStartHour"] >= 0
                else -1
            ),
            "endingMinute": (
                int(data["scheduledChargingEndHour"] * 60)
                if data["scheduledChargingEndHour"] >= 0
                else -1
            ),
            "monday": (scheduledChargingDays & 1) == 1,
            "tuesday": (scheduledChargingDays & 2) == 2,
            "wednesday": (scheduledChargingDays & 4) == 4,
            "thursday": (scheduledChargingDays & 8) == 8,
            "friday": (scheduledChargingDays & 16) == 16,
            "saturday": (scheduledChargingDays & 32) == 32,
            "sunday": (scheduledChargingDays & 64) == 64,
            "flexStartEnabled": self.getScheduledAmpsFlexStart(),
            "flexStartingMinute": (
                int(scheduledFlexTime[0] * 60) if scheduledFlexTime[0] >= 0 else -1
            ),
            "flexEndingMinute": (
                int(scheduledFlexTime[1] * 60) if scheduledFlexTime[1] >= 0 else -1
            ),
            "flexMonday": (scheduledFlexTime[2] & 1) == 1,
            "flexTuesday": (scheduledFlexTime[2] & 2) == 2,
            "flexWednesday": (scheduledFlexTime[2] & 4) == 4,
            "flexThursday": (scheduledFlexTime[2] & 8) == 8,
            "flexFriday": (scheduledFlexTime[2] & 16) == 16,
            "flexSaturday": (scheduledFlexTime[2] & 32) == 32,
            "flexSunday": (scheduledFlexTime[2] & 64) == 64,
            "flexBatterySize": self.getScheduledAmpsBatterySize(),
        }
        if self.settings["chargeNowTimeEnd"] > 0:
            chargingEndDTM = datetime.fromtimestamp(self.settings["chargeNowTimeEnd"])
            if chargingEndDTM > datetime.now():
                data["chargeNowTimeEnd"] = datetime.timestamp(chargingEndDTM)
        if self.settings["chargeNowAmps"] > 0:
            data["chargeNowAmps"] = self.settings["chargeNowAmps"]
        return data

    def getTimeLastTx(self):
        return self.getInterfaceModule().timeLastTx

    def getTWCbyVIN(self, vin):
        twc = None
        for slaveTWC in self.getSlaveTWCs():
            if slaveTWC.currentVIN == vin:
                twc = slaveTWC
        return twc

    def getVehicleVIN(self, slaveID, part):
        prefixByte = None
        if int(part) == 0:
            prefixByte = bytearray(b"\xfb\xee")
        if int(part) == 1:
            prefixByte = bytearray(b"\xfb\xef")
        if int(part) == 2:
            prefixByte = bytearray(b"\xfb\xf1")

        if prefixByte:
            self.sendRS485(
                prefixByte
                + self.TWCID
                + slaveID
                + bytearray(b"\x00\x00\x00\x00\x00\x00\x00\x00")
            )

    def deleteSlaveTWC(self, deleteSlaveID):
        for i in range(0, len(self.slaveTWCRoundRobin)):
            if self.slaveTWCRoundRobin[i].TWCID == deleteSlaveID:
                del self.slaveTWCRoundRobin[i]
                break
        try:
            del self.slaveTWCs[deleteSlaveID]
        except KeyError:
            pass
        # A retired TWC's plug session (its anonymous car) ends with it.
        try:
            twcid = "%02X%02X" % (deleteSlaveID[0], deleteSlaveID[1])
            self.vehicleRegistry.endPlugSession(twcid)
        except Exception as e:
            logger.warning("Plug session update failed: %s", e, exc_info=True)

    def getChargerLoad(self, ledgered: bool = True):
        # The watts charging draws through the meter, excluded from the
        # house's consumption under subtractChargerLoad: what the Gen2 slaves
        # report, what the Gen3 units read, and the watched cars charging at
        # home on chargers no TWC reports. Leaving any out counts a car's own
        # draw as house load, and a green policy then shrinks its offer.
        # ledgered=False leaves out the cars whose sessions the ledger carries.
        # Each source is priced at its own voltage and phases, which differ
        # between charging points (a 120 V mobile connector beside a 240 V
        # TWC); the power factor still follows the total amps
        gen3 = self.getModuleByName("Gen3TWCs")
        slaves = self.getSlaveTWCs()
        units = gen3.allEVSEs if gen3 else []
        amps = sum(s.reportedAmpsActual for s in slaves)
        amps += sum(u.currentAmps for u in units)
        amps += self.watch.chargingAmps(ledgered) if self.watch else 0
        watts = sum(s.convertAmpsToWatts(s.reportedAmpsActual) for s in slaves)
        watts += sum(u.convertAmpsToWatts(u.currentAmps) for u in units)
        watts += self.watch.chargingWatts(ledgered) if self.watch else 0
        return watts * self.getRealPowerFactor(amps)

    def getConsumption(self):
        consumptionVal = 0

        for key in self.consumptionValues:
            consumptionVal += float(self.consumptionValues[key])

        if consumptionVal < 0:
            consumptionVal = 0

        offset = self.getConsumptionOffset()
        if offset > 0:
            consumptionVal += offset

        return float(consumptionVal)

    def getConsumptionAmps(self):
        consumptionAmpsVal = 0

        for key in self.consumptionAmpsValues:
            consumptionAmpsVal += float(self.consumptionAmpsValues[key])

        if consumptionAmpsVal < 0:
            consumptionAmpsVal = 0

        return float(consumptionAmpsVal)

    def getFakeTWCID(self):
        return self.TWCID

    def getGeneration(self):
        generationVal = 0

        # Currently, our only logic is to add all of the values together
        for key in self.generationValues:
            generationVal += float(self.generationValues[key])

        if generationVal < 0:
            generationVal = 0

        offset = self.getConsumptionOffset()
        if offset < 0:
            generationVal -= offset

        return float(generationVal)

    def getGenerationOffset(self):
        # Returns the number of watts to subtract from the solar generation stats
        # This is consumption + charger load if subtractChargerLoad is enabled
        # Or simply consumption if subtractChargerLoad is disabled
        generationOffset = self.getConsumption()
        if self.subtractChargerLoad:
            generationOffset -= self.getChargerLoad()
        # Allow negative offset when EMS reports grid delivery instead of
        # generation. This means the offset increases the total generation.
        if generationOffset < 0 and not self.treatGenerationAsGridDelivery:
            generationOffset = 0
        return float(generationOffset)

    def getHomeLatLon(self):
        # Returns Lat/Lon coordinates to check if car location is
        # at home
        latlon = [10000, 10000]
        latlon[0] = float(self.settings.get("homeLat", 10000))
        latlon[1] = float(self.settings.get("homeLon", 10000))
        return latlon

    def getMaxAmpsForTargetGridUsage(self, targetA=0):
        # Calculate our current generation and consumption in amps
        generationA = float(self.convertWattsToAmps(self.getGeneration()))
        consumptionA = float(self.getConsumptionAmps())

        # Use consumption on all phases when the target is 0 or consumptionA
        # is not available
        if targetA == 0 or not consumptionA:
            consumptionA = float(self.convertWattsToAmps(self.getConsumption()))

        # When subtractChargerLoad is enabled, remove the charger's own draw
        # from consumptionA here (incremental step), consistent with what
        # getGenerationOffset() does for the de-novo step below.  Without this,
        # a charger drawing above its share (a car ramping up, or a brief
        # overshoot) drives consumptionA far above generationA, making
        # newOffer go deeply negative and clamping the result to 0 A even
        # though net available power is still positive.
        if self.subtractChargerLoad:
            chargerA = float(self.convertWattsToAmps(self.getChargerLoad()))
            consumptionA = max(0.0, consumptionA - chargerA)

        availableA = generationA + targetA - consumptionA

        # Calculate what we should offer to match the target (0 for green)
        #
        # The current offered shouldn't increase more than / must
        # decrease at least the current gap between available power and
        # consumption.

        currentOffer = max(
            int(self.getMaxAmpsToDivideAmongSlaves()),
            self.num_cars_charging_now() * self.config["config"]["minAmpsPerTWC"],
        )
        newOffer = currentOffer + availableA

        # This is the *de novo* calculation of how much we can offer
        generationOffsetA = self.convertWattsToAmps(self.getGenerationOffset())
        availableA = float(generationA + targetA - generationOffsetA)

        # Offer the smaller of the two, but not less than zero.
        amps = max(min(newOffer, availableA / self.getRealPowerFactor(availableA)), 0)
        return round(amps, 2)

    def getSlaveByID(self, twcid):
        return self.slaveTWCs[twcid]

    def getSlaveTWCID(self, twc):
        return self.slaveTWCRoundRobin[twc].TWCID

    def getSlaveTWC(self, id):
        return self.slaveTWCRoundRobin[id]

    def getSlaveTWCs(self):
        # A copy: other threads never iterate the serial thread's live list
        return list(self.slaveTWCRoundRobin)

    def getTotalAmpsInUse(self):
        # Returns the number of amps currently in use by all TWCs
        totalAmps = 0
        for slaveTWC in self.getSlaveTWCs():
            totalAmps += slaveTWC.reportedAmpsActual

        logger.debug("Total amps all slaves are using: " + str(totalAmps))
        return totalAmps

    def getVoltageMeasurement(self):
        slavesWithVoltage = [
            slave
            for slave in self.getSlaveTWCs()
            if (slave.voltsPhaseA > 0 or slave.voltsPhaseB > 0 or slave.voltsPhaseC > 0)
        ]
        if len(slavesWithVoltage) == 0:
            # No slaves support returning voltage
            return (
                self.config["config"].get("defaultVoltage", 240),
                self.config["config"].get("numberOfPhases", 1),
            )

        total = 0
        phases = 0

        # Detect number of active phases
        for slave in slavesWithVoltage:
            localPhases = 0
            if slave.voltsPhaseA:
                localPhases += 1
            if slave.voltsPhaseB:
                localPhases += 1
            if slave.voltsPhaseC:
                localPhases += 1

            if phases:
                if localPhases != phases:
                    logger.info(
                        "FATAL:  Mix of multi-phase TWC configurations not currently supported."
                    )
                    return (
                        self.config["config"].get("defaultVoltage", 240),
                        self.config["config"].get("numberOfPhases", 1),
                    )
            else:
                phases = localPhases

        total = sum(
            [
                (slave.voltsPhaseA + slave.voltsPhaseB + slave.voltsPhaseC)
                for slave in slavesWithVoltage
            ]
        )

        return (total / (phases * len(slavesWithVoltage)), phases)

    def hex_str(self, ba: bytearray):
        return " ".join("{:02X}".format(c) for c in ba)

    def loadSettings(self):
        # Loads the volatile application settings (such as charger timings,
        # API credentials, etc) from a JSON file

        # Step 1 - Load settings from JSON file
        fileName = self.config["config"]["settingsPath"] + "/settings.json"
        backupFileName = fileName + ".backup"

        # Read and parse the file(s) into a local with no lock held; the
        # result is assigned under settingsLock below.
        loaded = None
        loadSuccess = False
        if not os.path.exists(fileName):
            # No file and no backup: a fresh install. Start from empty and
            # fall through, so it gets the same defaults and normalisation
            # as a loaded file (built-in vehicle groups, registry, tokens).
            # A backup alone means a save stopped between its two renames.
            if not os.path.exists(backupFileName):
                loaded = {}
                loadSuccess = True
        else:
            with open(fileName, "r") as inconfig:
                try:
                    loaded = json.load(inconfig)
                    loadSuccess = True
                except Exception as e:
                    logger.info(
                        "There was an exception whilst loading settings file "
                        + fileName
                    )
                    logger.log(logging.DEBUG2, str(e))

        # If main file failed to load, try the backup
        if not loadSuccess and os.path.exists(backupFileName):
            logger.info(
                "Attempting to restore settings from backup file: " + backupFileName
            )
            try:
                with open(backupFileName, "r") as inconfig:
                    loaded = json.load(inconfig)
                    loadSuccess = True
                logger.info("Successfully restored settings from backup file")
                # Restore the backup to the main file
                try:
                    import shutil

                    shutil.copy2(backupFileName, fileName)
                    logger.info("Restored backup to main settings file")
                except Exception as restore_error:
                    logger.info(
                        f"Could not restore backup to main file: {restore_error}"
                    )
            except Exception as backup_error:
                logger.info("Failed to load backup settings file: " + str(backup_error))

        # If both files failed, show helpful message
        if not loadSuccess:
            logger.info(
                "Some data may have been loaded. This may be because the file is being created for the first time."
            )
            logger.info(
                "It may also be because you are upgrading from a TWCManager version prior to v1.1.4, which used the old settings file format."
            )
            logger.info(
                "If this is the case, you may need to locate the old config file and migrate some settings manually."
            )

        # Step 1b - every default key exists
        with self.settingsLock:
            if loaded is not None:
                self.settings = loaded
            for key, value in DEFAULT_SETTINGS.items():
                if key not in self.settings:
                    self.settings[key] = value
            registryBlob = self.settings.get("vehicleRegistry")
            budgetBlob = self.settings.get("watchBudget")
            spendBlob = self.settings.get("fleetSpend")
            ledgerBlob = self.settings.get("chargeLedger")
        # Normalises chargeLimits; dict work under the lock only
        self.heldLimits.load()
        # load() tolerates a missing or corrupt blob
        self.vehicleRegistry.load(registryBlob)
        self.watchBudget.load(budgetBlob)
        self.fleetSpend.load(spendBlob)
        # A watch made after this reads the blob itself
        if self.watch:
            self.watch.ledger.load(ledgerBlob)

        # Step 2 - Send settings to other modules
        # Migration and restore run whether or not token sync is on. The
        # sync source's startup sync has already run (every module is
        # registered by now); restoreSlot keeps its token over a saved
        # synced one, while a saved pasted or login token replaces it.
        carapi = self.getModuleByName("TeslaAPI")
        # Configured, not tokenSyncEnabled(): sync turns itself off when
        # the TeslaMate database is unreachable at startup, and a token it
        # saved must still count as synced.
        teslamateConfig = self.config.get("vehicle", {}).get("TeslaMate", {}) or {}
        syncConfigured = bool(teslamateConfig.get("syncTokens", False))
        # None when vehicle.teslaAPI is disabled: its saved tokens stay in
        # settings untouched, for when it is turned back on
        if carapi is not None:
            if carapi.migrateSavedTokens(self.settings, syncConfigured):
                # Writes the migrated keys, so a dropped TeslaMate refresh
                # token leaves settings.json too.
                self.queue_background_task({"cmd": "saveSettings"})
            carapi.restoreSlot(
                carapi.fleetSlot,
                self.settings.get("carApiBearerToken", ""),
                self.settings.get("carApiRefreshToken", ""),
                self.settings.get("carApiTokenExpireTime", ""),
                self.settings.get("carApiTokenSource") or "pasted",
            )
            carapi.restoreSlot(
                carapi.ownerSlot,
                self.settings.get("ownerApiBearerToken", ""),
                self.settings.get("ownerApiRefreshToken", ""),
                self.settings.get("ownerApiTokenExpireTime", ""),
                self.settings.get("ownerApiTokenSource") or "pasted",
            )

        # We start with vehicles, but this should be templated in future for all modules to both remove the above logic,
        # and to push settings logic out to the individual modules
        mods = self.getModulesByType("Vehicle")
        for mod in mods:
            # Optional: only TeslaBLE has settings to re-read
            if hasattr(mod["ref"], "updateSettings"):
                mod["ref"].updateSettings()

        # If particular details are missing from the Settings dict, create them
        with self.settingsLock:
            self.settings["VehicleGroups"] = self.settings.get("VehicleGroups") or {}
            if not self.settings["VehicleGroups"].get("Allow Charging", None):
                self.settings["VehicleGroups"]["Allow Charging"] = {
                    "Description": "Built-in Group - Vehicles in this Group can charge on managed TWCs",
                    "Built-in": 1,
                    "Members": [],
                }
            if not self.settings["VehicleGroups"].get("Deny Charging", None):
                self.settings["VehicleGroups"]["Deny Charging"] = {
                    "Description": "Built-in Group - Vehicles in this Group cannot charge on managed TWCs",
                    "Built-in": 1,
                    "Members": [],
                }
            # Fill in old defaults as bridge
            if not self.settings.get("sunrise", None):
                self.settings["sunrise"] = 6
            if not self.settings.get("sunset", None):
                self.settings["sunset"] = 20

    def master_id_conflict(self):
        # We're playing fake slave, and we got a message from a master with our TWCID.
        # By convention, as a slave we must change our TWCID because a master will not.
        self.TWCID[0] = random.randint(0, 0xFF)
        self.TWCID[1] = random.randint(0, 0xFF)

        # Real slaves change their sign during a conflict, so we do too.
        self.slaveSign[0] = random.randint(0, 0xFF)

        logger.info(
            "Master's TWCID matches our fake slave's TWCID.  "
            "Picked new random TWCID %02X%02X with sign %02X"
            % (self.TWCID[0], self.TWCID[1], self.slaveSign[0])
        )

    def newSlave(self, newSlaveID, maxAmps):
        try:
            return self.slaveTWCs[newSlaveID]
        except KeyError:
            pass

        slaveTWC = TWCSlave(newSlaveID, maxAmps, self.config, self)
        self.slaveTWCs[newSlaveID] = slaveTWC
        self.addSlaveTWC(slaveTWC)

        if self.countSlaveTWC() > 3:
            logger.info(
                "WARNING: More than 3 slave TWCs seen on network. Dropping oldest: "
                + self.hex_str(self.getSlaveTWCID(0))
                + "."
            )
            self.deleteSlaveTWC(self.getSlaveTWCID(0))

        return slaveTWC

    def num_cars_charging_now(self):
        # A pure count, safe from any thread
        return sum(s.isCharging for s in self.getSlaveTWCs())

    def observeChargingSessions(self):
        # Serial thread only: starts and ends charging sessions from what
        # the slaves report
        carsCharging, now = 0, self.vehicleRegistry.now()
        for slaveTWC in self.getSlaveTWCs():
            since = slaveTWC.plugCheckDue(now)
            if since is not None:
                check = lambda s=slaveTWC, t=since: self._plugSession(s, False, t)
                self.reconciler.submitJob(slaveTWC.twcid, "plugCheck", check)
            if slaveTWC.reportedAmpsActual >= 1.0:
                # Amps are flowing — cancel any pending session-end debounce
                slaveTWC.chargingDroppedBelowThresholdTime = 0

                if slaveTWC.isCharging == 0:
                    # We have detected that a vehicle has started charging on this Slave TWC
                    # Attempt to request the vehicle's VIN
                    slaveTWC.isCharging = 1
                    slaveTWC.lastChargingStart = time.time()
                    self.queue_background_task(
                        {
                            "cmd": "getVehicleVIN",
                            "slaveTWC": slaveTWC.TWCID,
                            "vinPart": 0,
                        }
                    )

                    # Record our VIN query timestamp
                    slaveTWC.lastVINQuery = time.time()
                    slaveTWC.vinQueryAttempt = 1

                    # Record start of current charging session
                    self.recordVehicleSessionStart(slaveTWC)
                    self._plugSession(slaveTWC, True)
            else:
                if slaveTWC.isCharging == 1:
                    # Amps have dropped below threshold. Start debounce timer to
                    # avoid bouncing session events during charge negotiation at
                    # startup (car can briefly drop to 0A before settling).
                    if slaveTWC.chargingDroppedBelowThresholdTime == 0:
                        slaveTWC.chargingDroppedBelowThresholdTime = time.time()

                    if time.time() - slaveTWC.chargingDroppedBelowThresholdTime >= 5:
                        # Amps have been below threshold for 5+ seconds — confirmed stop
                        slaveTWC.chargingDroppedBelowThresholdTime = 0

                        # Clear the VIN details for this slave and move the last
                        # vehicle's VIN to lastVIN
                        slaveTWC.VINData = ["", "", ""]
                        if slaveTWC.currentVIN:
                            slaveTWC.lastVIN = slaveTWC.currentVIN
                        slaveTWC.currentVIN = ""
                        self.updateVINStatus()

                        # Stop querying for Vehicle VIN
                        slaveTWC.lastVINQuery = 0
                        slaveTWC.vinQueryAttempt = 0

                        # Close off the current charging session
                        self.recordVehicleSessionEnd(slaveTWC)
                        # The next session lifts the car's own rate again
                        slaveTWC.plugSessions += 1
                        slaveTWC.isCharging = 0
                        slaveTWC.lastChargingStart = 0
                elif slaveTWC.reportedState in slaveTWC.PLUGGED_STATES:
                    # A car drawing nothing (asleep after a restart) is still
                    # plugged in: unnamed, it opens a session to attribute
                    if slaveTWC.vehicleKey is None:
                        self._plugSession(slaveTWC, True)
            carsCharging += slaveTWC.isCharging
            for module in self.getModulesByType("Status"):
                module["ref"].setStatus(
                    slaveTWC.TWCID,
                    "cars_charging",
                    "carsCharging",
                    slaveTWC.isCharging,
                    "",
                )
        logger.debug("Number of cars charging now: " + str(carsCharging))

        if carsCharging == 0:
            self.stopTimeout = datetime.max

    def queue_background_task(self, task, delay=0):
        if delay > 0:
            self.getBackgroundTasksLock()
            try:
                bisect.insort(
                    self.backgroundTasksDelayed,
                    (
                        datetime.now() + timedelta(seconds=delay),
                        next(self._delaySeq),
                        task,
                    ),
                )
            finally:
                self.releaseBackgroundTasksLock()
            return

        self.getBackgroundTasksLock()
        try:
            key = self._taskKey(task)
            if key in self.backgroundTasksCmds:
                # Some tasks are queued every heartbeat. To avoid wasting
                # memory, don't queue two of the same task.
                self.backgroundTasksCmds[key].update(task)
                return

            # Insert task['cmd'] in backgroundTasksCmds to prevent queuing another
            # task['cmd'] till we've finished handling this one.
            self.backgroundTasksCmds[key] = task
        finally:
            self.releaseBackgroundTasksLock()

        # Queue the task to be handled by background_tasks_thread.
        self.backgroundTasksQueue.put(task)

    def registerModule(self, module):
        # This function is used during module instantiation to either reference a
        # previously loaded module, or to instantiate a module for the first time
        if not module["ref"] and not module["modulename"]:
            logger.log(
                logging.INFO2,
                "registerModule called for module %s without an existing reference or a module to instantiate.",
                module["name"],
                extra={"colored": "red"},
            )
        elif module["ref"]:
            # If the reference is passed, it means this module has already been
            # instantiated and we should just refer to the existing instance

            # Check this module has not already been instantiated
            if not self.modules.get(module["name"], None):
                if not module["name"] in self.releasedModules:
                    logger.log(
                        logging.INFO7,
                        "Registered module %s",
                        module["name"],
                        extra={"colored": "red"},
                    )
                    self.modules[module["name"]] = {
                        "ref": module["ref"],
                        "type": module["type"],
                    }
            else:
                logger.log(
                    logging.INFO7,
                    "Avoided re-registration of module %s, which has already been loaded",
                    module["name"],
                    extra={"colored": "red"},
                )

    def recordVehicleSessionEnd(self, slaveTWC):
        # This function is called when a vehicle charge session ends.
        # If we have a last vehicle VIN set, close off the charging session
        # for this vehicle and save the settings.
        self.settings["Vehicles"] = self.settings.get("Vehicles") or {}
        if self.settings["Vehicles"].get(slaveTWC.lastVIN, None):
            if self.settings["Vehicles"][slaveTWC.lastVIN].get("startkWh", 0) > 0:
                # End current session
                delta = (
                    slaveTWC.lifetimekWh
                    - self.settings["Vehicles"][slaveTWC.lastVIN]["startkWh"]
                )
                self.settings["Vehicles"][slaveTWC.lastVIN]["startkWh"] = 0
                self.settings["Vehicles"][slaveTWC.lastVIN]["totalkWh"] += delta
                self.queue_background_task({"cmd": "saveSettings"})

        # Update Charge Session details in logging modules
        logger.info(
            "Charge Session Stopped for Slave TWC %02X%02X",
            slaveTWC.TWCID[0],
            slaveTWC.TWCID[1],
            extra={
                "logtype": "charge_sessions",
                "chargestate": "stop",
                "TWCID": slaveTWC.TWCID,
                "endkWh": slaveTWC.lifetimekWh,
                "endTime": int(time.time()),
                "endFormat": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            },
        )

    def recordVehicleSessionStart(self, slaveTWC):
        # Update Charge Session details in logging modules
        logger.info(
            "Charge Session Started for Slave TWC %02X%02X",
            slaveTWC.TWCID[0],
            slaveTWC.TWCID[1],
            extra={
                "logtype": "charge_sessions",
                "chargestate": "start",
                "TWCID": slaveTWC.TWCID,
                "startkWh": slaveTWC.lifetimekWh,
                "startTime": int(time.time()),
                "startFormat": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            },
        )

    def _plugSession(self, slaveTWC, begin, since=None):
        # Begun on the serial thread; ended on the BLE worker only when a check
        # after a status edge at since finds no car plugged in. A registry
        # call must not raise into either loop
        try:
            twcid = "%02X%02X" % (slaveTWC.TWCID[0], slaveTWC.TWCID[1])
            if begin:
                self.vehicleRegistry.beginPlugSession(twcid)
                self.attributePlugs([slaveTWC])
                return
            at = self.vehicleRegistry.vehicleAt(twcid)
            if at is None or at.isAnonymous and slaveTWC.reportedState:
                # An unnamed plug the TWC still shows is a car no check names
                return
            if slaveTWC.reportedAmpsActual >= 1:
                return  # a car drawing current is plugged in
            cars = Presence.candidates(self) if at.isAnonymous else [at]
            plugged = {v.key: Presence.checkPlug(self, v, since) for v in cars}
            logger.info("TWC %s: plugged in: %s", twcid, plugged)
            unknown = None in plugged.values() and True not in plugged.values()
            if unknown and slaveTWC.rechecked != since:
                slaveTWC.recheck = slaveTWC.rechecked = since
            if any(p is not False for p in plugged.values()):
                return
            if len(cars) == 1:
                v = cars[0]
                logger.info("TWC %s: unplugged, %s departs", twcid, v.key)
                v.observe("pluggedIn", False, "Gen2TWC", at=Presence.unpluggedAt(v))
            self.vehicleRegistry.endPlugSession(twcid)
        except Exception as e:
            logger.warning("Plug session update failed: %s", e, exc_info=True)

    def attributePlugs(self, slaves=None):
        # Each plug unnamed since just now or drawing current, on the BLE
        # worker
        reg = self.vehicleRegistry
        recent = reg.now() - Presence.PLUGGED_JUST_NOW
        for s in slaves or self.getSlaveTWCs():
            anon = reg.vehicleAt(s.twcid)
            new = getattr(anon, "isAnonymous", 0) and anon.markAt("plugIn") >= recent
            if new or getattr(anon, "isAnonymous", 0) and s.reportedAmpsActual >= 1:
                attribute = lambda s=s: Presence.attribute(
                    self,
                    s.twcid,
                    "Gen2TWC",
                    lambda: s.reportedAmpsMax,
                    s.reportedAmpsActual,
                )
                self.reconciler.submitJob(s.twcid, "attribute", attribute)

    def recordVehicleVIN(self, slaveTWC):
        twcid = "%02X%02X" % (slaveTWC.TWCID[0], slaveTWC.TWCID[1])
        # A VIN no known vehicle has is confirmed by a second matching read
        # before it creates a vehicle or a session record.
        try:
            status = self.vehicleRegistry.observeTwcVin(twcid, slaveTWC.currentVIN)
            if status == "pending":
                self.queue_background_task(
                    {"cmd": "getVehicleVIN", "slaveTWC": slaveTWC.TWCID, "vinPart": 0},
                    delay=5,
                )
                # retryVINQuery re-asks on the first read's budget if this
                # confirmation read is lost.
                slaveTWC.lastVINQuery = time.time()
                slaveTWC.vinQueryAttempt = 1
                return
        except Exception as e:
            logger.warning("Vehicle registry VIN update failed: %s", e)
            return
        if status != "confirmed":
            return

        vin = slaveTWC.currentVIN
        with self.settingsLock:
            # Record Slave TWC ID as being capable of reporting VINs, if it is
            # not already.
            slaves = self.settings["SlaveTWCs"] = self.settings.get("SlaveTWCs") or {}
            slaves[twcid] = slaves.get(twcid) or {}
            if not slaves[twcid].get("supportsVINQuery", 0):
                slaves[twcid]["supportsVINQuery"] = 1

            # Increment sessions counter for this VIN in persistent settings file
            self.settings["Vehicles"] = self.settings.get("Vehicles") or {}
            if not self.settings["Vehicles"].get(vin, None):
                self.settings["Vehicles"][vin] = {
                    "chargeSessions": 1,
                    "startkWh": slaveTWC.lifetimekWh,
                    "totalkWh": 0,
                }
            else:
                entry = self.settings["Vehicles"][vin]
                entry["chargeSessions"] = entry.get("chargeSessions", 0) + 1
                entry["startkWh"] = slaveTWC.lifetimekWh
                entry.setdefault("totalkWh", 0)
        # Saved outside the lock: the save serialises under it itself.
        self.queue_background_task({"cmd": "saveSettings"})

        # Update Charge Session details in logging modules
        logger.info(
            "Charge Session updated for Slave TWC %02X%02X",
            slaveTWC.TWCID[0],
            slaveTWC.TWCID[1],
            extra={
                "logtype": "charge_sessions",
                "chargestate": "update",
                "TWCID": slaveTWC.TWCID,
                "vehicleVIN": slaveTWC.currentVIN,
            },
        )
        vehicle = self.vehicleRegistry.get(vin)
        if vehicle is not None:
            Presence.learnHome(
                self, vehicle, vehicle.latest("lat"), vehicle.latest("lon")
            )
            onArrival(self, vehicle)

    def releaseBackgroundTasksLock(self):
        self.backgroundTasksLock.release()

    def releaseModule(self, path, module):
        # Removes a module from the modules dict
        # This ensures we do not continue to call the module if it is
        # inoperable
        deleted = False
        self.releasedModules.append(module)
        if self.modules.get(module, None):
            del self.modules[module]
            deleted = True

        # Remove from python sys.modules as well
        fullname = path + "." + module
        if modules.get(fullname, None):
            del modules[fullname]
            deleted = True

        if deleted:
            logger.log(
                logging.INFO7, "Released module %s", module, extra={"colored": "red"}
            )
        else:
            logger.warning("Tried to released module %s that was not loaded", module)

    def resetChargeNowAmps(self):
        # Sets chargeNowAmps back to zero, so we follow the green energy
        # tracking again
        with self.settingsLock:
            self.settings["chargeNowAmps"] = 0
            self.settings["chargeNowTimeEnd"] = 0
        self.queue_background_task({"cmd": "saveSettings"})

    def retryVINQuery(self):
        # For each Slave TWC, check if it's been more than 60 seconds since the last
        # VIN query without a VIN. If so, query again.
        for slaveTWC in self.getSlaveTWCs():
            if slaveTWC.isCharging == 1:
                if (
                    slaveTWC.lastVINQuery > 0
                    and slaveTWC.vinQueryAttempt < 6
                    and (not slaveTWC.currentVIN or self._vinPending(slaveTWC))
                ):
                    if (time.time() - slaveTWC.lastVINQuery) >= 60:
                        self.queue_background_task(
                            {
                                "cmd": "getVehicleVIN",
                                "slaveTWC": slaveTWC.TWCID,
                                "vinPart": 0,
                            }
                        )
                        slaveTWC.vinQueryAttempt += 1
                        slaveTWC.lastVINQuery = time.time()
            else:
                slaveTWC.lastVINQuery = 0

    def _vinPending(self, slaveTWC):
        try:
            twcid = "%02X%02X" % (slaveTWC.TWCID[0], slaveTWC.TWCID[1])
            return self.vehicleRegistry.isPending(twcid)
        except Exception as e:
            logger.warning("Vehicle registry pending check failed: %s", e)
            return False

    def _vehicleRemoved(self, key):
        # Forgotten means forgotten: its desired state and held limit go
        self.desired.forget(key)
        self.heldLimits.remove(key)

    def expireVehicles(self):
        # Forget unclaimed, unasserted vehicles unseen past the forget window
        expired = self.vehicleRegistry.expire()
        if expired:
            self.queue_background_task({"cmd": "saveSettings"})
        return expired

    def saveSettings(self):
        # Saves the volatile application settings (such as charger timings,
        # API credentials, etc) to a JSON file
        fileName = self.config["config"]["settingsPath"] + "/settings.json"
        tempFileName = fileName + ".tmp"
        backupFileName = fileName + ".backup"

        # Step 1 - Merge any config from other modules
        carapi = self.getModuleByName("TeslaAPI")
        with self.settingsLock:
            # A disabled TeslaAPI leaves the saved tokens as they are
            if carapi is not None:
                self.settings["carApiBearerToken"] = carapi.fleetSlot.accessToken
                self.settings["carApiRefreshToken"] = carapi.fleetSlot.refreshToken
                self.settings["carApiTokenExpireTime"] = carapi.fleetSlot.expireTime
                self.settings["ownerApiBearerToken"] = carapi.ownerSlot.accessToken
                self.settings["ownerApiRefreshToken"] = carapi.ownerSlot.refreshToken
                self.settings["ownerApiTokenExpireTime"] = carapi.ownerSlot.expireTime
                self.settings["carApiTokenSource"] = carapi.fleetSlot.source
                self.settings["ownerApiTokenSource"] = carapi.ownerSlot.source
            self.settings["vehicleRegistry"] = self.vehicleRegistry.toJSON()
            self.settings["watchBudget"] = self.watchBudget.toJSON()
            self.settings["fleetSpend"] = self.fleetSpend.toJSON()
            if self.watch:
                self.watch.ledger.prune(time.time())
                self.settings["chargeLedger"] = self.watch.ledger.toJSON()
            try:
                # Keep default arguments (C encoder): adding indent/default/cls
                # would reintroduce the concurrent-mutation race.
                payload = json.dumps(self.settings)
            except TypeError as e:
                logger.info("Exception raised while attempting to save settings file:")
                logger.info(str(e))
                self.lastSaveFailed = 1
                return

        # Step 2 - Write the serialised settings to a JSON file atomically,
        # outside the lock so file I/O never blocks settings writers
        # Use temp file + rename to ensure atomic write and prevent corruption
        try:
            # Write to temp file first
            with open(tempFileName, "w") as outconfig:
                outconfig.write(payload)
                outconfig.flush()
                os.fsync(outconfig.fileno())

            # Create backup of existing file if it exists
            if os.path.exists(fileName):
                try:
                    os.replace(fileName, backupFileName)
                except OSError:
                    # If backup creation fails, continue anyway
                    pass

            # Atomically move temp to final location
            os.replace(tempFileName, fileName)

            self.lastSaveFailed = 0
        except PermissionError as e:
            logger.info(
                "Permission Denied trying to save to settings.json. Please check the permissions of the file and try again."
            )
            self.lastSaveFailed = 1
            # Clean up temp file if it exists
            if os.path.exists(tempFileName):
                try:
                    os.remove(tempFileName)
                except:
                    pass
        except (TypeError, OSError, IOError) as e:
            logger.info("Exception raised while attempting to save settings file:")
            logger.info(str(e))
            self.lastSaveFailed = 1
            # Clean up temp file if it exists
            if os.path.exists(tempFileName):
                try:
                    os.remove(tempFileName)
                except:
                    pass

    def send_master_linkready1(self):
        logger.log(logging.INFO8, "Send master linkready1")

        # When master is powered on or reset, it sends 5 to 7 copies of this
        # linkready1 message followed by 5 copies of linkready2 (I've never seen
        # more or less than 5 of linkready2).
        #
        # This linkready1 message advertises master's TWCID to other slaves on the
        # network.
        # If a slave happens to have the same id as master, it will pick a new
        # random TWCID. Other than that, slaves don't seem to respond to linkready1.

        # linkready1 and linkready2 are identical except FC E1 is replaced by FB E2
        # in bytes 2-3. Both messages will cause a slave to pick a new id if the
        # slave's id conflicts with master.
        # If a slave stops sending heartbeats for awhile, master may send a series
        # of linkready1 and linkready2 messages in seemingly random order, which
        # means they don't indicate any sort of startup state.

        # linkready1 is not sent again after boot/reset unless a slave sends its
        # linkready message.
        # At that point, linkready1 message may start sending every 1-5 seconds, or
        # it may not be sent at all.
        # Behaviors I've seen:
        #   Not sent at all as long as slave keeps responding to heartbeat messages
        #   right from the start.
        #   If slave stops responding, then re-appears, linkready1 gets sent
        #   frequently.

        # One other possible purpose of linkready1 and/or linkready2 is to trigger
        # an error condition if two TWCs on the network transmit those messages.
        # That means two TWCs have rotary switches setting them to master mode and
        # they will both flash their red LED 4 times with top green light on if that
        # happens.

        # Also note that linkready1 starts with FC E1 which is similar to the FC D1
        # message that masters send out every 4 hours when idle. Oddly, the FC D1
        # message contains all zeros instead of the master's id, so it seems
        # pointless.

        # I also don't understand the purpose of having both linkready1 and
        # linkready2 since only two or more linkready2 will provoke a response from
        # a slave regardless of whether linkready1 was sent previously. Firmware
        # trace shows that slaves do something somewhat complex when they receive
        # linkready1 but I haven't been curious enough to try to understand what
        # they're doing. Tests show neither linkready1 or 2 are necessary. Slaves
        # send slave linkready every 10 seconds whether or not they got master
        # linkready1/2 and if a master sees slave linkready, it will start sending
        # the slave master heartbeat once per second and the two are then connected.
        self.getInterfaceModule().send(
            bytearray(b"\xfc\xe1")
            + self.TWCID
            + self.masterSign
            + bytearray(b"\x00\x00\x00\x00\x00\x00\x00\x00")
        )

    def send_master_linkready2(self):
        logger.log(logging.INFO8, "Send master linkready2")

        # This linkready2 message is also sent 5 times when master is booted/reset
        # and then not sent again if no other TWCs are heard from on the network.
        # If the master has ever seen a slave on the network, linkready2 is sent at
        # long intervals.
        # Slaves always ignore the first linkready2, but respond to the second
        # linkready2 around 0.2s later by sending five slave linkready messages.
        #
        # It may be that this linkready2 message that sends FB E2 and the master
        # heartbeat that sends fb e0 message are really the same, (same FB byte
        # which I think is message type) except the E0 version includes the TWC ID
        # of the slave the message is intended for whereas the E2 version has no
        # recipient TWC ID.
        #
        # Once a master starts sending heartbeat messages to a slave, it
        # no longer sends the global linkready2 message (or if it does,
        # they're quite rare so I haven't seen them).
        self.getInterfaceModule().send(
            bytearray(b"\xfb\xe2")
            + self.TWCID
            + self.masterSign
            + bytearray(b"\x00\x00\x00\x00\x00\x00\x00\x00")
        )

    def send_slave_linkready(self):
        # In the message below, \x1F\x40 (hex 0x1f40 or 8000 in base 10) refers to
        # this being a max 80.00Amp charger model.
        # EU chargers are 32A and send 0x0c80 (3200 in base 10).
        #
        # I accidentally changed \x1f\x40 to \x2e\x69 at one point, which makes the
        # master TWC immediately start blinking its red LED 6 times with top green
        # LED on. Manual says this means "The networked Wall Connectors have
        # different maximum current capabilities".
        msg = (
            bytearray(b"\xfd\xe2")
            + self.TWCID
            + self.slaveSign
            + bytearray(b"\x1f\x40\x00\x00\x00\x00\x00\x00")
        )
        if self.protocolVersion == 2:
            msg += bytearray(b"\x00\x00")

        self.getInterfaceModule().send(msg)

    def sendStartCommand(self):
        # This function will loop through each of the Slave TWCs, and send them the start command.
        for slaveTWC in self.getSlaveTWCs():
            self.sendRS485(
                bytearray(b"\xfc\xb1")
                + self.TWCID
                + slaveTWC.TWCID
                + bytearray(b"\x00\x00\x00\x00\x00\x00\x00\x00\x00")
            )

    def sendStopCommand(self, subTWC=None):
        # This function will loop through each of the Slave TWCs, and send them the stop command.
        # If the subTWC parameter is supplied, we only stop the specified TWC
        for slaveTWC in self.getSlaveTWCs():
            if (not subTWC) or (subTWC == slaveTWC.TWCID):
                self.sendRS485(
                    bytearray(b"\xfc\xb2")
                    + self.TWCID
                    + slaveTWC.TWCID
                    + bytearray(b"\x00\x00\x00\x00\x00\x00\x00\x00\x00")
                )

    def setPolicyLimit(self, limit, transition):
        # transition: a policy change, a decision that ends an adopted value
        self.policyLimit = limit
        applyPolicyLimit(self, limit, decision=transition)

    def setChargeNowAmps(self, amps):
        # Accepts a number of amps to define the amperage at which we
        # should charge
        if amps > self.config["config"]["wiringMaxAmpsAllTWCs"]:
            logger.info(
                "setChargeNowAmps failed because specified amps are above wiringMaxAmpsAllTWCs"
            )
        elif amps < 0:
            logger.info("setChargeNowAmps failed as specified amps is less than 0")
        else:
            with self.settingsLock:
                self.settings["chargeNowAmps"] = amps

    def setChargeNowTimeEnd(self, timeadd):
        with self.settingsLock:
            self.settings["chargeNowTimeEnd"] = time.time() + timeadd

    def setConsumption(self, source, value):
        # Accepts consumption values from one or more data sources
        # For now, this gives a sum value of all, but in future we could
        # average across sources perhaps, or do a primary/secondary priority
        self.consumptionValues[source] = value

    def setConsumptionAmps(self, source, value):
        self.consumptionAmpsValues[source] = value

    def setGeneration(self, source, value):
        # Some EMS modules report generation as a negative value (e.g. -5000W
        # means 5000W generated). Negate such values so the rest of the code
        # always works with positive generation watts.
        if value < 0:
            value = -value
        self.generationValues[source] = value

    def setHomeLat(self, lat):
        with self.settingsLock:
            self.settings["homeLat"] = lat

    def setHomeLon(self, lon):
        with self.settingsLock:
            self.settings["homeLon"] = lon

    def setMasterTWCID(self, twcid):
        # This is called when TWCManager is in Slave mode, to track the
        # master's TWCID
        self.masterTWCID = twcid

    def setLimitAmpsToDivideAmongSlaves(self, amps):
        # Use backgroundTasksLock to prevent changing limitAmpsToDivideAmongSlaves
        # if the main thread is in the middle of examining and later using
        # that value.
        with self.backgroundTasksLock:
            if amps > self.config["config"]["wiringMaxAmpsAllTWCs"]:
                # Never tell the slaves
                # to draw more amps than the physical charger wiring can handle.
                amps = self.config["config"]["wiringMaxAmpsAllTWCs"]

            self.limitAmpsToDivideAmongSlaves = amps

    def setMaxAmpsToDivideAmongSlaves(self, amps):
        # A policy's charge_amps can resolve to a string from settings or
        # config JSON. Parse it before taking the lock; a value that isn't a
        # number raises ValueError here.
        if isinstance(amps, str):
            amps = float(amps) if "." in amps else int(amps)

        # Use backgroundTasksLock to prevent changing maxAmpsToDivideAmongSlaves
        # if the main thread is in the middle of examining and later using
        # that value.
        with self.backgroundTasksLock:
            if amps > self.config["config"]["wiringMaxAmpsAllTWCs"]:
                # Never tell the slaves to draw more amps than the physical
                # charger wiring can handle.
                logger.error(
                    "ERROR: specified maxAmpsToDivideAmongSlaves "
                    + str(amps)
                    + " > wiringMaxAmpsAllTWCs "
                    + str(self.config["config"]["wiringMaxAmpsAllTWCs"])
                    + ".\nSee notes above wiringMaxAmpsAllTWCs in the 'Configuration parameters' section."
                )
                amps = self.config["config"]["wiringMaxAmpsAllTWCs"]

            self.maxAmpsToDivideAmongSlaves = amps

        # Now that we have updated the maxAmpsToDivideAmongSlaves, send update
        # to console / MQTT / etc
        self.queue_background_task({"cmd": "updateStatus"})

    def setNonScheduledAmpsMax(self, amps):
        with self.settingsLock:
            self.settings["nonScheduledAmpsMax"] = amps

    def setScheduledAmpsDaysBitmap(self, bitmap):
        with self.settingsLock:
            self.settings["scheduledAmpsDaysBitmap"] = bitmap

    def setScheduledAmpsBatterySize(self, batterySize):
        if batterySize > 40:
            with self.settingsLock:
                self.settings["scheduledAmpsBatterySize"] = batterySize

    def setScheduledAmpsMax(self, amps):
        with self.settingsLock:
            self.settings["scheduledAmpsMax"] = amps

    def setScheduledAmpsStartHour(self, hour):
        with self.settingsLock:
            self.settings["scheduledAmpsStartHour"] = hour

    def setScheduledAmpsEndHour(self, hour):
        with self.settingsLock:
            self.settings["scheduledAmpsEndHour"] = hour

    def setScheduledAmpsFlexStart(self, enabled):
        with self.settingsLock:
            self.settings["scheduledAmpsFlexStart"] = enabled

    def historyWatts(self):
        # The current bucket's mean so far: what /api/getHistory shows live
        total, n = self.historyBucket
        return total / n if n else 0

    def sampleHistory(self):
        # Once a control tick: every charger the meter sees, as the charger
        # load counts them, so history needs no Gen2 TWC; Fleet-only cars come
        # from the ledger instead. At each five-minute boundary the bucket's
        # mean is kept for two days
        total, n = self.historyBucket
        now = datetime.now().astimezone()
        if now < self.nextHistorySnap:
            self.historyBucket = (total + self.getChargerLoad(ledgered=False), n + 1)
            return
        snaptime, watts = self.nextHistorySnap, self.historyWatts()
        self.historyBucket = (0.0, 0)
        self.advanceHistorySnap()
        if watts <= 0:
            return
        start = (snaptime - timedelta(minutes=5)).isoformat(timespec="seconds")
        with self.settingsLock:
            kept = [
                e
                for e in self.settings.get("history", [])
                if datetime.fromisoformat(e[0]) >= now - timedelta(days=2)
            ]
            self.settings["history"] = kept + [(start, watts)]
        self.queue_background_task({"cmd": "saveSettings"})

    def startCarsCharging(self, vin=None):
        # Desired state, decided again each cycle: the reconciler sends it
        # once per our own write, a limit first. vin is a registry key (a VIN
        # or an anon: key); None is every present car
        self._wantCharging(vin, True)
        if int(self.settings.get("chargeStopMode", 1)) == 1:
            policy = self.getModuleByName("Policy")
            if policy:
                policy.clearOverride()

    def stopCarsCharging(self, vin=None):
        # The opposite of startCarsCharging. chargeStopMode picks how: 1 the
        # car (BLE, the Tesla API), 2 refusing to answer the slaves, 3 the
        # TWC stop command; 2 and 3 are the Gen2 provider's, which the
        # reconciler reaches once a free stop is not to be had
        self._wantCharging(vin, False)
        if int(self.settings.get("chargeStopMode", 1)) == 1:
            if self.stopTimeout == datetime.max:
                self.stopTimeout = datetime.now() + timedelta(seconds=10)
            elif datetime.now() > self.stopTimeout:
                policy = self.getModuleByName("Policy")
                if policy:
                    policy.overrideLimit()

    def stopRespondingToSlaves(self):
        # Every slave stops charging once we go quiet; resumes after a minute.
        # The expiry first: the serial thread reads both without the lock, and
        # a 0 seen with the old expiry would be reset at once
        with self.settingsLock:
            self.settings["respondToSlavesExpiry"] = time.time() + 60
            self.settings["respondToSlaves"] = 0

    def tokenSyncEnabled(self):
        # TODO: Should not be hardcoded
        # Check if any modules are performing token sync from other projects or interfaces
        # if so, we do not prompt locally for authentication and we don't use our own settings
        tokenSync = False

        if self.getModuleByName("TeslaMateVehicle"):
            if self.getModuleByName("TeslaMateVehicle").syncTokens:
                tokenSync = True

        return tokenSync

    def translateModuleNameToConfig(self, modulename):
        # This function takes a module name (eg. EMS.Fronius) and returns a config section (Sources.Fronius)
        # It makes it easier for us to determine where a module's config should be
        configloc = ["", ""]
        if modulename[0] == "Control":
            configloc[0] = "control"
            configloc[1] = str(modulename[1]).replace("Control", "")
        elif modulename[0] == "EMS":
            configloc[0] = "sources"
            configloc[1] = modulename[1]
        elif modulename[0] == "Interface":
            configloc[0] = "interface"
            configloc[1] = modulename[1]
        elif modulename[0] == "Logging":
            configloc[0] = "logging"
            configloc[1] = str(modulename[1]).replace("Logging", "")
        elif modulename[0] == "Status":
            configloc[0] = "status"
            configloc[1] = str(modulename[1]).replace("Status", "")
        elif modulename[0] == "Pricing":
            configloc[0] = "pricing"
            configloc[1] = str(modulename[1]).replace("Pricing", "")
        else:
            return modulename

        return configloc

    def updateSlaveLifetime(self, sender, kWh, vPA, vPB, vPC):
        for slaveTWC in self.getSlaveTWCs():
            if slaveTWC.TWCID == sender:
                slaveTWC.setLifetimekWh(kWh)
                slaveTWC.setVoltage(vPA, vPB, vPC)

    def updateVINStatus(self):
        # update current and last VIN IDs for each Slave to all Status modules
        for slaveTWC in self.getSlaveTWCs():
            for module in self.getModulesByType("Status"):
                module["ref"].setStatus(
                    slaveTWC.TWCID,
                    "current_vehicle_vin",
                    "currentVehicleVIN",
                    slaveTWC.currentVIN,
                    "",
                )
            for module in self.getModulesByType("Status"):
                module["ref"].setStatus(
                    slaveTWC.TWCID,
                    "last_vehicle_vin",
                    "lastVehicleVIN",
                    slaveTWC.lastVIN,
                    "",
                )

    def refreshingTotalAmpsInUseStatus(self):
        for module in self.getModulesByType("Status"):
            module["ref"].setStatus(
                bytes("all", "UTF-8"),
                "total_amps_in_use",
                "totalAmpsInUse",
                self.getTotalAmpsInUse(),
                "A",
            )

    def getRealPowerFactor(self, amps):
        realPowerFactorMinAmps = self.config["config"].get("realPowerFactorMinAmps", 1)
        realPowerFactorMaxAmps = self.config["config"].get("realPowerFactorMaxAmps", 1)
        minAmps = self.config["config"]["minAmpsPerTWC"]
        maxAmps = self.config["config"]["wiringMaxAmpsAllTWCs"]
        if minAmps == maxAmps:
            return realPowerFactorMaxAmps
        else:
            return (
                (amps - minAmps)
                / (maxAmps - minAmps)
                * (realPowerFactorMaxAmps - realPowerFactorMinAmps)
            ) + realPowerFactorMinAmps

    def rotl(self, num, bits):
        bit = num & (1 << (bits - 1))
        num <<= 1
        if bit:
            num |= 1
        num &= 2**bits - 1

        return num
