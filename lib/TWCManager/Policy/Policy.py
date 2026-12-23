import copy
import datetime
import logging
import time
import threading
import traceback
from TWCManager.Logging.LoggerFactory import LoggerFactory

logger = LoggerFactory.get_logger("Policy", "Policy")


class Policy:
    active_policy = None

    # This is the default charge policy.  It can be overridden or extended.
    default_policy = [
        # The first policy table entry is for chargeNow. This will fire if
        # chargeNowAmps is set to a positive integer and chargeNowTimeEnd
        # is less than or equal to the current timestamp
        {
            "name": "Charge Now",
            "match": [
                "settings.chargeNowAmps",
                "settings.chargeNowTimeEnd",
                "settings.chargeNowTimeEnd",
            ],
            "condition": ["gt", "gt", "gt"],
            "value": [0, 0, "now"],
            "charge_amps": "settings.chargeNowAmps",
            "charge_limit": "config.chargeNowLimit",
        },
        # Check if we are currently within the Scheduled Amps charging schedule.
        # If so, charge at the specified number of amps.
        {
            "name": "Scheduled Charging",
            "match": ["checkScheduledCharging()"],
            "condition": ["eq"],
            "value": [1],
            "charge_amps": "settings.scheduledAmpsMax",
            "charge_limit": "config.scheduledLimit",
        },
        # If we are within Track Green Energy schedule, charging will be
        # performed based on the amount of solar energy being produced.
        # Don't bother to check solar generation before 6am or after
        # 8pm. Sunrise in most U.S. areas varies from a little before
        # 6am in Jun to almost 7:30am in Nov before the clocks get set
        # back an hour. Sunset can be ~4:30pm to just after 8pm.
        # Also skip if the user has set Non-Scheduled action to Do Not Charge (2).
        {
            "name": "Track Green Energy",
            "match": [
                "tm_hour",
                "tm_hour",
                "settings.hourResumeTrackGreenEnergy",
                "settings.nonScheduledAction",
            ],
            "condition": ["gte", "lt", "lte", "ne"],
            "value": ["settings.sunrise", "settings.sunset", "tm_hour", 2],
            "background_task": "checkGreenEnergy",
            "charge_limit": "config.greenEnergyLimit",
        },
        # If all else fails (ie no other policy match), we will charge at
        # nonScheduledAmpsMax, unless overridden with nonScheduledAction,
        # which may cause us to Track Green Energy instead.
        {
            "name": "Non Scheduled Charging",
            "match": ["settings.nonScheduledAction"],
            "condition": ["lt"],
            "value": [3],
            "charge_amps": "settings.nonScheduledAmpsMax",
            "charge_limit": "config.nonScheduledLimit",
        },
        # Non-Scheduled Track Green Energy (if configured)
        # If selected in the Web UI, instead of falling back to non-scheduled
        # amps, we'll fall back to non-scheduled Track Green Energy
        {
            "name": "Track Green Energy",
            "match": ["settings.nonScheduledAction"],
            "condition": ["eq"],
            "value": [3],
            "background_task": "checkGreenEnergy",
            "charge_limit": "config.greenEnergyLimit",
        },
    ]
    limitOverride = False
    master = None
    policyCheckInterval = 30

    def __init__(self, master):
        # Policy evaluation runs on its own thread (see start()) so module
        # I/O done by policy conditions never stalls the serial main loop.
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._evalLock = threading.Lock()
        self._thread = None
        self.master = master
        self.config = self.master.config
        # The config's extensions edit this list in place, so each instance
        # needs its own.
        self.charge_policy = copy.deepcopy(self.default_policy)

        # Override Charge Policy if specified
        config_policy = self.config.get("policy")
        overriding = []  # entries that, while active, hold no car to its request
        if config_policy:
            if len(config_policy.get("override", [])) > 0:
                # Policy override specified, just override in place without processing the
                # extensions
                self.charge_policy = config_policy.get("override")
                names = [p.get("name") for p in self.charge_policy]
                if "Scheduled Charging" in names:
                    overriding = self.charge_policy[: names.index("Scheduled Charging")]
            else:
                config_extend = config_policy.get("extend", {})

                # Get additional restrictions
                for name, restrictions in config_extend.get("restrictions", {}).items():
                    restricted = self.getPolicyByName(name)
                    for key in ("match", "condition", "value"):
                        restricted[key] += restrictions.get(key, [])

                # Get webhooks
                for name, hooks in config_extend.get("webhooks", {}).items():
                    hooked = self.getPolicyByName(name)
                    hooked["webhooks"] = hooks

                # Green Energy Latching
                if "greenEnergyLatch" in self.config["config"]:
                    self.charge_policy[2]["latch_period"] = self.config["config"][
                        "greenEnergyLatch"
                    ]

                # Insert optional policy extensions into policy list:
                #   After - Inserted before Non-Scheduled Charging
                #   Before - Inserted after Charge Now
                #   Emergency - Inserted at the beginning
                for name, position in [("after", 3), ("before", 1), ("emergency", 0)]:
                    self.charge_policy[position:position] = config_extend.get(name, [])
                overriding = config_extend.get("emergency", [])

            # Set the Policy Check Interval if specified
            policy_engine = config_policy.get("engine")
            if policy_engine:
                if policy_engine.get("policyCheckInterval"):
                    self.policyCheckInterval = self._parseInterval(
                        policy_engine.get("policyCheckInterval")
                    )
        # An entry's own mark wins. Only True is filled in, so an unmarked
        # default entry still equals its default_policy original
        named = [p for p in self.charge_policy if p.get("name") == "Charge Now"]
        for entry in overriding + named:
            entry.setdefault("overrides_requests", True)
        self._battery = "minBatteryLevelAtHome" in repr(self.charge_policy)

    @staticmethod
    def _parseInterval(value):
        # The interval feeds Event.wait(); a non-numeric value would kill the
        # policy thread and a tiny/negative one would busy-loop it.
        try:
            interval = float(value)
        except (TypeError, ValueError):
            logger.error(
                f"Invalid policyCheckInterval {value!r}; using 30 seconds",
                extra={"colored": "red"},
            )
            return 30
        if not interval >= 1.0:
            logger.warning(
                f"policyCheckInterval {value!r} is below 1 second; using 1 second"
            )
            return 1.0
        if interval > threading.TIMEOUT_MAX:
            logger.warning(
                f"policyCheckInterval {value!r} is too large; "
                f"using {threading.TIMEOUT_MAX} seconds"
            )
            return threading.TIMEOUT_MAX
        return interval

    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run, name="PolicyEvaluation", daemon=True
        )
        self._thread.start()

    def stop(self):
        # Shutdown: start no further evaluations. An evaluation already in
        # progress finishes; the thread is not joined.
        self._stopping.set()
        self._wake.set()

    def applyPolicyImmediately(self):
        # Wake the policy thread; evaluation happens there, not on the caller.
        if not self._stopping.is_set():
            self._wake.set()

    def _run(self):
        try:
            while not self._stopping.is_set():
                try:
                    self.setChargingPerPolicy()
                except Exception as e:
                    logger.error(
                        f"PolicyError: {traceback.format_exc()}, occurred when evaluating policy: {e}",
                        extra={"colored": "red"},
                    )
                self._wake.wait(timeout=self.policyCheckInterval)
                self._wake.clear()
        except BaseException:
            logger.error(
                f"Policy evaluation thread died: {traceback.format_exc()}",
                extra={"colored": "red"},
            )
            raise

    def setChargingPerPolicy(self):
        # This function is called for the purpose of evaluating the charging
        # policy and matching the first rule which matches our scenario.

        # Once we have determined the maximum number of amps for all slaves to
        # share based on the policy, we call setMaxAmpsToDivideAmongSlaves to
        # distribute the designated power amongst slaves.

        # Cadence is owned by the policy thread (see start()); this evaluates
        # now. The lock keeps evaluations from overlapping.
        if self._stopping.is_set():
            return
        with self._evalLock:
            if self._stopping.is_set():
                return
            self._evaluate()
            self._publishSettings()

    def _publishSettings(self):
        # The settings that MQTT can control, on every evaluation: the Status
        # modules send only what changed. Sent as strings because the web form
        # stores strings and the control modules store numbers.
        settings = self.master.settings
        # An expired Charge Now keeps its amps in the settings
        running = settings.get("chargeNowTimeEnd", 0) > time.time()
        for underscore, camelcase, value, unit in (
            (
                "non_scheduled_amps_max",
                "nonScheduledAmpsMax",
                settings.get("nonScheduledAmpsMax", 0),
                "A",
            ),
            (
                "non_scheduled_action",
                "nonScheduledAction",
                settings.get("nonScheduledAction", 1),
                "",
            ),
            (
                "charge_now_amps",
                "chargeNowAmps",
                settings.get("chargeNowAmps", 0) if running else 0,
                "A",
            ),
        ):
            for module in self.master.getModulesByType("Status"):
                module["ref"].setStatus(
                    bytes("config", "UTF-8"), underscore, camelcase, str(value), unit
                )

    def _evaluate(self):
        for policy in self.charge_policy:
            # Check if the policy is within its latching period
            latched = False
            if "__latchTime" in policy:
                if time.time() < policy["__latchTime"]:
                    latched = True
                else:
                    del policy["__latchTime"]

            matched = self.checkConditions(
                policy["match"], policy["condition"], policy["value"]
            )

            if latched or matched:
                # Yes, we will now enforce policy
                logger.log(
                    logging.INFO7,
                    "All policy conditions have matched. Policy chosen is %s",
                    policy["name"],
                    extra={"colored": "red"},
                )
                self.enforcePolicy(policy, matched)

                # Now, finish processing
                return
            else:
                logger.log(logging.INFO8, "Policy conditions were not matched.")
                continue

        # No policy has matched; keep the current policy. A custom policy
        # list need not end in a catch-all, so until one matches there is
        # no policy to keep and charging is left as it is.
        current = self.getPolicyByName(self.active_policy)
        if current:
            self.enforcePolicy(current)

    def enforcePolicy(self, policy, updateLatch=False):
        transition = self.active_policy != str(policy["name"])
        if transition:
            self.fireWebhook("exit")

            logger.info(
                "New policy selected; changing to %s",
                policy["name"],
                extra={"colored": "red"},
            )
            self.active_policy = str(policy["name"])
            self.limitOverride = False
            self.fireWebhook("enter")

        if updateLatch and "latch_period" in policy:
            policy["__latchTime"] = time.time() + policy["latch_period"] * 60

        # Determine which value to set the charging to
        if "charge_amps" in policy:
            self.master.setMaxAmpsToDivideAmongSlaves(
                self.policyValue(policy["charge_amps"])
            )
            logger.debug("Charge at %.2f" % self.policyValue(policy["charge_amps"]))

        # If a background task is defined for this policy, queue it
        bgt = policy.get("background_task", None)
        if bgt:
            self.master.queue_background_task({"cmd": bgt})

        # If we are not checking green energy already but we need to, queue that
        # as well.
        if bgt != "checkGreenEnergy":
            watch = getattr(self.master, "watch", None)
            alwaysPoll = self.config.get("policy", {}).get("alwaysPollEMS", False) or (
                watch is not None and watch.wantsEMS()
            )
            maxAmps = self.config.get("config", {}).get("maxAmpsAllowedFromGrid", None)
            if alwaysPoll or maxAmps or self.policyIsGreen():
                self.master.queue_background_task({"cmd": "checkGreenEnergy"})

        # If any Pricing module is active, refresh pricing in the background so
        # price attributes (e.g. importPrice) are current before the next policy
        # evaluation reads them. If a module also offers Forecasting, warm the
        # forecast too so cheapWindowActive is up to date. This is only a
        # refresh trigger; it adds nothing to the policy macro language.
        pricingModules = self.master.getModulesByType("Pricing")
        if pricingModules:
            self.master.queue_background_task({"cmd": "getPricing"})
            for module in pricingModules:
                try:
                    if module["ref"].getCapabilities("Forecasting"):
                        self.master.queue_background_task({"cmd": "getPricingForecast"})
                        break
                except Exception:
                    continue

        # Before limitOverride reads the amps, which include held cars'
        requests = self.master.chargeRequests
        blockedBy = policy["name"] if policy.get("overrides_requests") else None
        try:
            requests.update(datetime.datetime.now(), blockedBy)
        except Exception:
            # Limits and departure restores must still run this pass
            logger.exception("Charge requests failed; holding no car this pass")
            requests.drop()
        # If a charge limit is defined for this policy, apply it
        limit = limit = self.policyValue(policy.get("charge_limit", -1))
        # limitOverride lowers the charge limit below current SOC to force the car
        # to stop charging via the API. Only apply it when we are actually trying
        # to stop charging (maxAmps == 0); otherwise a stale override from a
        # previous stop attempt would incorrectly cap the limit when charging
        # resumes.
        chargeAmps = self.master.getMaxAmpsToDivideAmongSlaves()
        # Without the Tesla API (disabled in config) the battery level is not
        # known, so there is no limit to lower below it
        carapi = self.master.getModuleByName("TeslaAPI")
        if self.limitOverride and chargeAmps == 0 and carapi is not None:
            currentCharge = carapi.minBatteryLevelAtHome - 1
            if currentCharge < 50:
                currentCharge = 50
            limit = currentCharge if limit == -1 else min(limit, currentCharge)
        elif self.limitOverride and chargeAmps > 0:
            # Charging has resumed; clear the override so the limit is restored
            self.limitOverride = False
        # A new policy is a decision: it ends a limit the user set in the car
        self.master.setPolicyLimit(
            limit if 50 <= limit <= 100 else None, transition=transition
        )

        # Report current policy via Status modules
        for module in self.master.getModulesByType("Status"):
            module["ref"].setStatus(
                bytes("all", "UTF-8"),
                "current_policy",
                "currentPolicy",
                policy["name"],
                "",
            )

    def fireWebhook(self, hook):
        policy = self.getPolicyByName(self.active_policy)
        if policy:
            url = policy.get("webhooks", {}).get(hook, None)
            if url:
                self.master.queue_background_task({"cmd": "webhook", "url": url})

    def getPolicyByName(self, name):
        for policy in self.charge_policy:
            if policy["name"] == name:
                return policy
        return None

    def getActivePolicyAction(self):
        # getActivePolicyAction returns an integer value depending on what
        # charging action the currently active policy is following. Values
        # correspond to nonScheduledAction values in settings.json:
        # 1 ... fixed rate charging
        # 2 ... do not charge
        # 3 ... track green energy charging
        # <None> will be returned if self.active_policy is not (yet) set
        if self.active_policy == None:
            return None
        if self.policyIsGreen():
            return 3
        else:
            policy = self.getPolicyByName(self.active_policy)
            if int(self.policyValue(policy.get("charge_amps", 0))) > 0:
                return 1
            else:
                return 2

    def policyValue(self, value):
        # policyValue is a macro to allow charging policy to refer to things
        # such as EMS module values or settings. This allows us to control
        # charging via policy.
        ltNow = time.localtime()

        # Anything other than a string can only be a literal value
        if not isinstance(value, str):
            return value

        # If value is "now", substitute with current timestamp
        if value == "now":
            return time.time()

        # If value is "tm_*", substitute with time component
        if value.startswith("tm_") and hasattr(ltNow, value):
            return getattr(ltNow, value)

        # The remaining checks are case-sensitive!
        #
        # If value refers to a function, execute the function and capture the
        # output
        if value in [
            "getMaxAmpsToDivideGreenEnergy()",
            "getMaxAmpsForTargetGridUsage()",
        ]:
            return self.master.getMaxAmpsForTargetGridUsage()
        elif value == "checkScheduledCharging()":
            return self.master.checkScheduledCharging()

        # If value is tiered, split it up
        if value.find(".") != -1:
            pieces = value.split(".")

            # If value refers to a setting, return the setting
            if pieces[0] == "settings":
                val = self.master.settings.get(pieces[1], 0)
                # Settings loaded from JSON are strings; cast numeric values
                if isinstance(val, str):
                    try:
                        val = float(val) if "." in val else int(val)
                    except (ValueError, TypeError):
                        pass
                return val
            elif pieces[0] == "config":
                return self.config["config"].get(pieces[1], 0)
            elif pieces[0] == "modules":
                module = None
                if pieces[1] in self.master.modules:
                    module = self.master.getModuleByName(pieces[1])
                    return getattr(module, pieces[2], value)

        # None of the macro conditions matched, return the value as is
        return value

    def policyIsGreen(self):
        current = self.getPolicyByName(self.active_policy)
        if current:
            return current.get("charge_amps", None) is None
        return False

    def doesConditionMatch(self, match, condition, value, exitOn):
        matchValue = self.policyValue(match)
        value = self.policyValue(value)

        logger.log(
            logging.INFO8,
            f"Evaluating Policy match (%s [{matchValue}]), condition (%s), value (%s)",
            match,
            condition,
            value,
            extra={"colored": "red"},
        )

        if all([isinstance(a, list) for a in (matchValue, condition, value)]):
            return self.checkConditions(matchValue, condition, value, not exitOn)

        # Convert numeric strings to numbers for comparison
        def to_number(val):
            if isinstance(val, str):
                try:
                    return float(val) if "." in val else int(val)
                except (ValueError, TypeError):
                    return val
            return val

        # A setting may be saved as a number or as its string; the two
        # compare equal. Non-numeric strings pass through unchanged.
        if condition in ("gt", "gte", "lt", "lte", "eq", "ne"):
            matchValue = to_number(matchValue)
            value = to_number(value)
        if condition in ("gt", "gte", "lt", "lte"):
            # An unresolved reference (a module not loaded, a price not known)
            # never matches a numeric comparison
            if not all(isinstance(v, (int, float)) for v in (matchValue, value)):
                return False

        # Perform comparison
        if condition == "gt":
            # Match must be greater than value
            return True if matchValue > value else False
        elif condition == "gte":
            # Match must be greater than or equal to value
            return True if matchValue >= value else False
        elif condition == "lt":
            # Match must be less than value
            return True if matchValue < value else False
        elif condition == "lte":
            # Match must be less than or equal to value
            return True if matchValue <= value else False
        elif condition == "eq":
            # Match must be equal to value
            return True if matchValue == value else False
        elif condition == "ne":
            # Match must not be equal to value
            return True if matchValue != value else False
        elif condition == "false":
            # Condition: false is a method to ensure a policy entry
            # is never matched, possibly for testing purposes
            return False
        elif condition == "none":
            # No condition exists.
            return True
        else:
            raise ValueError("Unknown condition " + condition)

    # exitOn = False returns True if all conditions are True, else False ==> AND
    # exitOn = True returns True if any condition is True, else False ==> OR
    def checkConditions(self, matches, conditions, values, exitOn=False):
        for match, condition, value in zip(matches, conditions, values):
            if self.doesConditionMatch(match, condition, value, exitOn) == exitOn:
                return exitOn
        return not exitOn

    def readsBattery(self) -> bool:
        # A policy names a module's minBatteryLevelAtHome, or the limit
        # override stands, which reads the Tesla API cars'
        return self._battery or self.limitOverride

    def overrideLimit(self):
        self.limitOverride = True

    def clearOverride(self):
        self.limitOverride = False
