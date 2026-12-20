"""
Unit tests for TWCManager Policy module.

Tests core policy matching, condition evaluation, and policy selection logic.
"""

import pytest
import time
from unittest.mock import Mock, MagicMock, patch


class TestPolicyConditionMatching:
    """Test individual condition matching logic."""
    
    @pytest.fixture
    def mock_master(self):
        """Create a mock master object."""
        master = Mock()
        master.config = {
            "config": {
                "chargeNowLimit": 100,
                "scheduledLimit": 80,
                "greenEnergyLimit": 60,
                "nonScheduledLimit": 50,
            },
            "policy": {}
        }
        master.settings = {
            "chargeNowAmps": 0,
            "chargeNowTimeEnd": 0,
            "scheduledAmpsMax": 16,
            "nonScheduledAmpsMax": 8,
            "nonScheduledAction": 1,
            "sunrise": 6,
            "sunset": 20,
            "hourResumeTrackGreenEnergy": 6,
        }
        master.getModuleByName = Mock(return_value=Mock())
        master.getModulesByType = Mock(return_value=[])
        return master
    
    @pytest.fixture
    def policy(self, mock_master):
        """Create a Policy instance with mock master."""
        from TWCManager.Policy.Policy import Policy
        return Policy(mock_master)
    
    @pytest.mark.parametrize(
        "match, condition, value, expected",
        [
            ("10", "gt", "5", True),
            ("10", "gt", "10", False),
            # Compared as text, "9" would sort after "10"
            ("9", "gt", "10", False),
            ("9.5", "lt", "10", True),
            ("10", "gte", "10", True),
            ("9", "gte", "10", False),
            ("10", "lt", "10", False),
            ("9", "lt", "10", True),
            ("10", "lte", "10", True),
            ("11", "lte", "10", False),
            ("10", "eq", "10", True),
            ("10", "eq", "5", False),
            # The setting is the int 1; the policy writes it quoted
            ("settings.nonScheduledAction", "eq", "1", True),
            ("settings.nonScheduledAction", "ne", "1", False),
            # Text that is not a number still compares as text
            ("ON_PEAK", "eq", "ON_PEAK", True),
            ("10", "ne", "10", False),
            ("10", "ne", "5", True),
            ("x", "false", "x", False),
            ("x", "none", "x", True),
        ],
    )
    def test_condition(self, policy, match, condition, value, expected):
        assert policy.doesConditionMatch(match, condition, value, False) is expected

    def test_condition_invalid(self, policy):
        """Test invalid condition raises ValueError."""
        with pytest.raises(ValueError, match="Unknown condition"):
            policy.doesConditionMatch("10", "invalid", "5", False)


class TestPolicyValueMacros:
    """Test policy value macro substitution."""
    
    @pytest.fixture
    def mock_master(self):
        """Create a mock master object."""
        master = Mock()
        master.config = {
            "config": {
                "chargeNowLimit": 100,
                "testValue": 42,
            },
            "policy": {}
        }
        master.settings = {
            "chargeNowAmps": 32,
            "scheduledAmpsMax": 16,
        }
        master.modules = {}
        master.getModuleByName = Mock(return_value=Mock())
        master.getModulesByType = Mock(return_value=[])
        return master
    
    @pytest.fixture
    def policy(self, mock_master):
        """Create a Policy instance with mock master."""
        from TWCManager.Policy.Policy import Policy
        return Policy(mock_master)
    
    def test_now_macro(self, policy):
        """Test 'now' macro returns current timestamp."""
        before = time.time()
        result = policy.policyValue("now")
        after = time.time()
        assert before <= result <= after
    
    def test_settings_macro(self, policy):
        """Test settings macro retrieves setting value."""
        assert policy.policyValue("settings.chargeNowAmps") == 32
    
    def test_settings_macro_default(self, policy):
        """Test settings macro returns 0 for missing setting."""
        assert policy.policyValue("settings.nonexistent") == 0
    
    def test_config_macro(self, policy):
        """Test config macro retrieves config value."""
        assert policy.policyValue("config.testValue") == 42
    
    def test_config_macro_default(self, policy):
        """Test config macro returns 0 for missing config."""
        assert policy.policyValue("config.nonexistent") == 0
    
    def test_scheduled_charging_function(self, policy):
        """Test checkScheduledCharging() function call."""
        policy.master.checkScheduledCharging = Mock(return_value=1)
        assert policy.policyValue("checkScheduledCharging()") == 1
        policy.master.checkScheduledCharging.assert_called_once()


class TestPricingPolicyValue:
    """Pricing integration: a Pricing module's price resolves and matches
    through the generic modules.<Name>.<attr> policy macro, the same way
    Storm Watch (modules.TeslaPowerwall2.stormWatch) does. No engine changes."""

    @pytest.fixture
    def mock_master(self):
        master = Mock()
        master.config = {"config": {"maxImportPrice": 0.30}, "policy": {}}
        master.settings = {}
        # A stub pricing module exposing importPrice/exportPrice attributes
        pricing = Mock()
        pricing.importPrice = 0.42
        pricing.exportPrice = 0.08
        # The resolver requires the name to be present in master.modules
        master.modules = {"StaticPricing": {"ref": pricing, "type": "Pricing"}}
        master.getModuleByName = Mock(return_value=pricing)
        master.getModulesByType = Mock(return_value=[])
        return master

    @pytest.fixture
    def policy(self, mock_master):
        from TWCManager.Policy.Policy import Policy
        return Policy(mock_master)

    def test_import_price_attribute_resolves(self, policy):
        assert policy.policyValue("modules.StaticPricing.importPrice") == 0.42

    def test_export_price_attribute_resolves(self, policy):
        assert policy.policyValue("modules.StaticPricing.exportPrice") == 0.08

    def test_unknown_module_falls_through_to_literal(self, policy):
        # A price condition referencing an unloaded module must not raise; it
        # returns the token unchanged (which will not match numerically).
        value = "modules.NotLoadedPricing.importPrice"
        assert policy.policyValue(value) == value

    def test_price_over_ceiling_matches_emergency_rule(self, policy):
        # The shipped example rule: import price (0.42) > config.maxImportPrice
        # (0.30) -> condition matches -> charging would be stopped (charge_amps 0).
        assert policy.doesConditionMatch(
            "modules.StaticPricing.importPrice", "gt", "config.maxImportPrice", False
        ) is True

    def test_price_under_ceiling_does_not_match(self, policy):
        policy.master.getModuleByName.return_value.importPrice = 0.10
        policy.master.modules["StaticPricing"]["ref"].importPrice = 0.10
        assert policy.doesConditionMatch(
            "modules.StaticPricing.importPrice", "gt", "config.maxImportPrice", False
        ) is False

    def test_bool_still_compares_numerically(self, policy):
        assert policy.doesConditionMatch(True, "gte", 1, False) is True

    def test_unresolved_module_never_matches_numeric(self, policy):
        # An unloaded module leaves the macro text; comparing it with a number
        # must not match, nor raise and abort the whole evaluation
        for cond in ("gt", "gte", "lt", "lte"):
            assert policy.doesConditionMatch(
                "modules.AmberPricing.importPrice", cond, 0.5, False
            ) is False


class TestCheckConditions:
    """Test multiple condition checking (AND/OR logic)."""
    
    @pytest.fixture
    def mock_master(self):
        """Create a mock master object."""
        master = Mock()
        master.config = {"config": {}, "policy": {}}
        master.settings = {}
        master.getModuleByName = Mock(return_value=Mock())
        master.getModulesByType = Mock(return_value=[])
        return master
    
    @pytest.fixture
    def policy(self, mock_master):
        """Create a Policy instance with mock master."""
        from TWCManager.Policy.Policy import Policy
        return Policy(mock_master)
    
    def test_all_conditions_true_and_logic(self, policy):
        """Test AND logic: all conditions must be true."""
        matches = ["10", "20", "30"]
        conditions = ["gt", "gt", "gt"]
        values = ["5", "10", "20"]
        assert policy.checkConditions(matches, conditions, values, exitOn=False) is True
    
    def test_one_condition_false_and_logic(self, policy):
        """Test AND logic: one false condition fails."""
        matches = ["10", "5", "30"]
        conditions = ["gt", "gt", "gt"]
        values = ["5", "10", "20"]
        assert policy.checkConditions(matches, conditions, values, exitOn=False) is False
    
    def test_all_conditions_false_or_logic(self, policy):
        """Test OR logic: all false conditions fail."""
        matches = ["5", "5", "5"]
        conditions = ["gt", "gt", "gt"]
        values = ["10", "10", "10"]
        assert policy.checkConditions(matches, conditions, values, exitOn=True) is False
    
    def test_one_condition_true_or_logic(self, policy):
        """Test OR logic: one true condition succeeds."""
        matches = ["5", "20", "5"]
        conditions = ["gt", "gt", "gt"]
        values = ["10", "10", "10"]
        assert policy.checkConditions(matches, conditions, values, exitOn=True) is True


class TestPolicySelection:
    """Test policy selection and enforcement."""
    
    @pytest.fixture
    def mock_master(self):
        """Create a mock master object."""
        master = Mock()
        master.config = {
            "config": {
                "chargeNowLimit": 100,
                "scheduledLimit": 80,
                "greenEnergyLimit": 60,
                "nonScheduledLimit": 50,
            },
            "policy": {}
        }
        master.settings = {
            "chargeNowAmps": 0,
            "chargeNowTimeEnd": 0,
            "scheduledAmpsMax": 16,
            "nonScheduledAmpsMax": 8,
            "nonScheduledAction": 1,
        }
        master.getModuleByName = Mock(return_value=Mock())
        master.getModulesByType = Mock(return_value=[])
        master.setMaxAmpsToDivideAmongSlaves = Mock()
        master.queue_background_task = Mock()
        return master
    
    @pytest.fixture
    def policy(self, mock_master):
        """Create a Policy instance with mock master."""
        from TWCManager.Policy.Policy import Policy
        return Policy(mock_master)
    
    def test_get_policy_by_name_found(self, policy):
        """Test getPolicyByName returns correct policy."""
        result = policy.getPolicyByName("Charge Now")
        assert result is not None
        assert result["name"] == "Charge Now"
    
    def test_get_policy_by_name_not_found(self, policy):
        """Test getPolicyByName returns None for missing policy."""
        result = policy.getPolicyByName("Nonexistent Policy")
        assert result is None
    
    def test_policy_is_green_true(self, policy):
        """Test policyIsGreen returns true for green energy policy."""
        policy.active_policy = "Track Green Energy"
        assert policy.policyIsGreen() is True
    
    def test_policy_is_green_false(self, policy):
        """Test policyIsGreen returns false for non-green policy."""
        policy.active_policy = "Charge Now"
        assert policy.policyIsGreen() is False
    
    def test_policy_is_green_no_active(self, policy):
        """Test policyIsGreen returns false when no policy active."""
        policy.active_policy = None
        assert policy.policyIsGreen() is False
    
    def test_get_active_policy_action_green(self, policy):
        """Test getActivePolicyAction returns 3 for green energy."""
        policy.active_policy = "Track Green Energy"
        assert policy.getActivePolicyAction() == 3
    
    def test_get_active_policy_action_charging(self, policy):
        """Test getActivePolicyAction returns 1 for charging."""
        policy.active_policy = "Charge Now"
        policy.master.settings["chargeNowAmps"] = 32
        assert policy.getActivePolicyAction() == 1
    
    def test_get_active_policy_action_no_charge(self, policy):
        """Test getActivePolicyAction returns 2 for no charge."""
        policy.active_policy = "Non Scheduled Charging"
        policy.master.settings["nonScheduledAmpsMax"] = 0
        assert policy.getActivePolicyAction() == 2
    
    def test_get_active_policy_action_none(self, policy):
        """Test getActivePolicyAction returns None when no policy active."""
        policy.active_policy = None
        assert policy.getActivePolicyAction() is None
    
    def test_enforce_sets_the_policy_limit_on_the_master(self, policy):
        """The policy's charge limit goes to master.setPolicyLimit: None for
        no limit, the override's limit while charging is stopped, and a
        transition only when the policy changed."""
        master = policy.master
        master.getModuleByName = Mock(return_value=Mock(minBatteryLevelAtHome=70))
        master.getMaxAmpsToDivideAmongSlaves = Mock(return_value=0)
        master.vehicleRegistry.attached = Mock(return_value=[])
        policy.enforcePolicy({"name": "Charge Now", "charge_limit": 90})
        master.setPolicyLimit.assert_called_with(90, transition=True)
        policy.limitOverride = True
        policy.enforcePolicy({"name": "Charge Now", "charge_limit": 90})
        master.setPolicyLimit.assert_called_with(69, transition=False)
        policy.enforcePolicy({"name": "Track Green Energy", "charge_limit": 40})
        master.setPolicyLimit.assert_called_with(None, transition=True)
        assert not master.queue_background_task.call_args_list or all(
            c.args[0].get("cmd") != "applyChargeLimit"
            for c in master.queue_background_task.call_args_list
        )

    def test_a_disabled_tesla_api_leaves_the_policy_limit_alone(self, policy):
        """vehicle.teslaAPI disabled: no battery level to lower the limit
        below, so the override sets nothing and nothing raises."""
        master = policy.master
        master.getModuleByName = Mock(return_value=None)
        master.getMaxAmpsToDivideAmongSlaves = Mock(return_value=0)
        master.vehicleRegistry.attached = Mock(return_value=[])
        policy.active_policy = "Charge Now"  # a change of policy clears it
        policy.limitOverride = True
        policy.enforcePolicy({"name": "Charge Now", "charge_limit": 90})
        master.setPolicyLimit.assert_called_with(90, transition=False)

    @pytest.mark.parametrize("wants", [True, False])
    def test_a_non_green_policy_polls_the_meter_when_the_watch_wants_it(
        self, policy, wants
    ):
        master = policy.master
        master.watch = Mock(wantsEMS=Mock(return_value=wants))
        master.getModuleByName = Mock(return_value=Mock(minBatteryLevelAtHome=70))
        master.getMaxAmpsToDivideAmongSlaves = Mock(return_value=0)
        master.vehicleRegistry.attached = Mock(return_value=[])
        policy.enforcePolicy({"name": "Non Scheduled Charging", "charge_amps": 6})
        queued = [
            c.args[0].get("cmd") for c in master.queue_background_task.call_args_list
        ]
        assert ("checkGreenEnergy" in queued) is wants

    def test_no_pricing_refresh_queued_without_pricing_modules(self, policy):
        """With no Pricing modules loaded, enforcePolicy queues neither
        getPricing nor getPricingForecast (behaviour unchanged for existing
        users)."""
        master = policy.master
        master.getModuleByName = Mock(return_value=Mock(minBatteryLevelAtHome=70))
        master.getMaxAmpsToDivideAmongSlaves = Mock(return_value=0)
        master.vehicleRegistry.attached = Mock(return_value=[])
        master.getModulesByType = Mock(return_value=[])
        policy.enforcePolicy({"name": "Charge Now", "charge_amps": 6})
        queued = [
            c.args[0].get("cmd") for c in master.queue_background_task.call_args_list
        ]
        assert "getPricing" not in queued
        assert "getPricingForecast" not in queued

    def test_forecasting_module_queues_price_and_forecast_refresh(self, policy):
        """When a Forecasting-capable Pricing module is loaded, enforcePolicy
        queues both a price refresh and a forecast refresh so the attributes
        are current before the next evaluation."""
        master = policy.master
        master.getModuleByName = Mock(return_value=Mock(minBatteryLevelAtHome=70))
        master.getMaxAmpsToDivideAmongSlaves = Mock(return_value=0)
        master.vehicleRegistry.attached = Mock(return_value=[])

        forecastModule = Mock()
        forecastModule.getCapabilities = Mock(
            side_effect=lambda c: c == "Forecasting"
        )

        def _modulesByType(t):
            return [{"name": "AmberPricing", "ref": forecastModule}] if t == "Pricing" else []

        master.getModulesByType = Mock(side_effect=_modulesByType)
        policy.enforcePolicy({"name": "Charge Now", "charge_amps": 6})
        queued = [
            c.args[0].get("cmd") for c in master.queue_background_task.call_args_list
        ]
        assert "getPricing" in queued
        assert "getPricingForecast" in queued

    def test_non_forecasting_module_queues_price_refresh_only(self, policy):
        """A Pricing module without Forecasting triggers a price refresh but no
        forecast refresh."""
        master = policy.master
        master.getModuleByName = Mock(return_value=Mock(minBatteryLevelAtHome=70))
        master.getMaxAmpsToDivideAmongSlaves = Mock(return_value=0)
        master.vehicleRegistry.attached = Mock(return_value=[])

        staticModule = Mock()
        staticModule.getCapabilities = Mock(return_value=False)

        def _modulesByType(t):
            return [{"name": "StaticPricing", "ref": staticModule}] if t == "Pricing" else []

        master.getModulesByType = Mock(side_effect=_modulesByType)
        policy.enforcePolicy({"name": "Charge Now", "charge_amps": 6})
        queued = [
            c.args[0].get("cmd") for c in master.queue_background_task.call_args_list
        ]
        assert "getPricing" in queued
        assert "getPricingForecast" not in queued


class FakeClock:
    """Stands in for the time module Policy reads: epoch seconds the test
    sets, with tm_* fields from UTC so tm_hour does not depend on the host."""

    def __init__(self, now=0.0):
        self.now = now

    def time(self):
        return self.now

    def localtime(self):
        return time.gmtime(self.now)


@pytest.fixture
def clock(monkeypatch):
    import TWCManager.Policy.Policy as module

    fake = FakeClock()
    monkeypatch.setattr(module, "time", fake)
    return fake


def realPolicy(policies=None, settings=None, config=None, extend=None):
    # A real TWCMaster receives the amps; only its background queue is faked
    from TWCManager.Policy.Policy import Policy
    from tests.unit.gen2_helpers import pureGen2

    m = pureGen2(feed=0, config=config, slaves=0)
    if policies is not None:
        m.config["policy"] = {"override": policies}
    if extend is not None:
        m.config["policy"] = {"extend": extend}
    m.settings.update(settings or {})
    return Policy(m)


def chosen(policy):
    return policy.active_policy, policy.master.maxAmpsToDivideAmongSlaves


# Built in a function: evaluation stores latch state in the dicts
def selectionPolicies():
    return [
        {
            "name": "Storm",
            "match": ["settings.storm"],
            "condition": ["eq"],
            "value": [1],
            "charge_amps": 0,
        },
        {
            "name": "Boost",
            "match": ["settings.boostAmps"],
            "condition": ["gt"],
            "value": [0],
            "charge_amps": "settings.boostAmps",
        },
        {
            "name": "Night",
            "match": ["tm_hour", "tm_hour"],
            "condition": ["gte", "lt"],
            "value": [1, 6],
            "charge_amps": "config.nightAmps",
        },
        {
            "name": "Home",
            "match": ["settings.away"],
            "condition": ["ne"],
            "value": [1],
            "charge_amps": 10,
        },
    ]


HOUR = 3600


class TestPolicySelectionOrder:
    """setChargingPerPolicy picks the first policy, in configured order, whose
    conditions all match, and divides that policy's amps among the TWCs."""

    @pytest.mark.parametrize(
        "settings, hour, want",
        [
            # Storm, Boost and Night all match: the first configured wins
            ({"storm": 1, "boostAmps": 20}, 3, ("Storm", 0)),
            ({"boostAmps": 20}, 3, ("Boost", 20)),
            # Settings saved from JSON are strings
            ({"boostAmps": "16"}, 12, ("Boost", 16)),
            ({}, 1, ("Night", 24)),
            ({}, 5, ("Night", 24)),
            ({}, 6, ("Home", 10)),
            ({}, 0, ("Home", 10)),
        ],
    )
    def test_first_matching_policy_sets_its_amps(self, clock, settings, hour, want):
        base = {"storm": 0, "boostAmps": 0, "away": 0}
        policy = realPolicy(
            selectionPolicies(), dict(base, **settings), config={"nightAmps": 24}
        )
        clock.now = hour * HOUR
        policy.setChargingPerPolicy()
        assert chosen(policy) == want

    def test_no_match_keeps_the_active_policy(self, clock):
        policy = realPolicy(
            selectionPolicies(),
            {"storm": 0, "boostAmps": 0, "away": 1},
            config={"nightAmps": 24},
        )
        clock.now = 3 * HOUR
        policy.setChargingPerPolicy()
        assert chosen(policy) == ("Night", 24)
        clock.now = 12 * HOUR  # nothing matches now
        policy.config["config"]["nightAmps"] = 20
        policy.setChargingPerPolicy()
        assert chosen(policy) == ("Night", 20)

    def test_no_match_before_any_policy_leaves_charging_alone(self, clock):
        # An override list need not end in a catch-all
        policy = realPolicy(
            selectionPolicies(),
            {"storm": 0, "boostAmps": 0, "away": 1},
            config={"nightAmps": 24},
        )
        before = policy.master.maxAmpsToDivideAmongSlaves
        clock.now = 12 * HOUR
        policy.setChargingPerPolicy()
        assert chosen(policy) == (None, before)

    @pytest.mark.parametrize(
        "endOffset, want",
        [
            (3600, ("Charge Now", 32)),
            # Charge Now's end time has passed: fall back to non-scheduled
            (0, ("Non Scheduled Charging", 8)),
        ],
    )
    def test_default_charge_now_runs_until_its_end_time(self, clock, endOffset, want):
        clock.now = 1_700_000_000
        policy = realPolicy(
            settings={
                "chargeNowAmps": 32,
                "chargeNowTimeEnd": clock.now + endOffset,
                "nonScheduledAmpsMax": 8,
                "nonScheduledAction": 1,
            }
        )
        policy.setChargingPerPolicy()
        assert chosen(policy) == want

    def test_extensions_stay_with_their_instance(self, clock):
        clock.now = 1_700_000_000
        never = {"match": ["none"], "condition": ["false"], "value": [0]}
        realPolicy(extend={"restrictions": {"Charge Now": never}})
        policy = realPolicy(
            settings={"chargeNowAmps": 32, "chargeNowTimeEnd": clock.now + 3600}
        )
        policy.setChargingPerPolicy()
        assert chosen(policy) == ("Charge Now", 32)


class TestPolicyLatch:
    """A matched policy with latch_period (minutes) stays selected for that
    long after its conditions stop matching; only a real match re-arms it."""

    def test_latch_holds_then_expires(self, clock):
        solar = {
            "name": "Solar",
            "match": ["settings.sunny"],
            "condition": ["eq"],
            "value": [1],
            "charge_amps": 16,
            "latch_period": 2,
        }
        fallback = {
            "name": "Fallback",
            "match": ["settings.sunny"],
            "condition": ["none"],
            "value": [0],
            "charge_amps": 6,
        }
        policy = realPolicy([solar, fallback])
        steps = [
            (0, 1, "Solar"),  # matched: latched until 120
            (60, 0, "Solar"),  # latched; does not extend the latch
            (119, 0, "Solar"),
            (120, 0, "Fallback"),
            (130, 1, "Solar"),  # latched until 250
            (200, 1, "Solar"),  # matched again: latched until 320
            (300, 0, "Solar"),
            (320, 0, "Fallback"),
        ]
        seen = []
        for t, sunny, _ in steps:
            clock.now = t
            policy.master.settings["sunny"] = sunny
            policy.setChargingPerPolicy()
            seen.append((t, sunny, policy.active_policy))
        assert seen == steps
        assert policy.master.maxAmpsToDivideAmongSlaves == 6


class TestPolicyThread:
    """Policy evaluation runs on its own thread, never the serial main loop."""

    WAIT = 2.0

    @pytest.fixture
    def mock_master(self):
        master = Mock()
        master.config = {"config": {}, "policy": {}}
        master.settings = {}
        master.getModuleByName = Mock(return_value=Mock())
        master.getModulesByType = Mock(return_value=[])
        return master

    @pytest.fixture
    def policy(self, mock_master):
        from TWCManager.Policy.Policy import Policy

        p = Policy(mock_master)
        p.policyCheckInterval = 3600
        yield p
        p.stop()

    @staticmethod
    def wait_until(predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.005)
        return predicate()

    def recorder(self, policy, gate=None):
        """Replace the evaluation with a recorder; optionally block on `gate`."""
        import threading

        calls = []
        entered = threading.Event()

        def fake():
            calls.append(time.monotonic())
            entered.set()
            if gate is not None:
                gate.wait(self.WAIT)

        policy.setChargingPerPolicy = fake
        return calls, entered

    def test_start_evaluates_immediately(self, policy):
        calls, _ = self.recorder(policy)
        policy.start()
        assert self.wait_until(lambda: len(calls) >= 1)

    def test_apply_immediately_wakes_thread(self, policy):
        calls, _ = self.recorder(policy)
        policy.start()
        assert self.wait_until(lambda: len(calls) >= 1)
        policy.applyPolicyImmediately()
        assert self.wait_until(lambda: len(calls) >= 2, timeout=1.0)

    def test_apply_immediately_does_not_block_on_running_evaluation(self, policy):
        import threading

        gate = threading.Event()
        exited = threading.Event()
        calls, entered = self.recorder(policy, gate)
        inner = policy.setChargingPerPolicy

        def wrapped():
            inner()
            exited.set()

        policy.setChargingPerPolicy = wrapped
        policy.start()
        assert entered.wait(self.WAIT)
        policy.applyPolicyImmediately()
        # Had the wake waited for the evaluation, the evaluation would be over
        assert not exited.is_set()
        gate.set()
        assert self.wait_until(lambda: len(calls) >= 2)

    def test_periodic_evaluation_without_wake(self, policy):
        policy.policyCheckInterval = 0.05
        calls, _ = self.recorder(policy)
        policy.start()
        assert self.wait_until(lambda: len(calls) >= 3)

    def test_exception_is_logged_and_thread_survives(self, policy):
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("powerwall unreachable")

        policy.setChargingPerPolicy = flaky
        with patch("TWCManager.Policy.Policy.logger") as log:
            policy.start()
            assert self.wait_until(lambda: len(calls) >= 1)
            policy.applyPolicyImmediately()
            assert self.wait_until(lambda: len(calls) >= 2)
            assert log.error.called

    def test_start_is_idempotent(self, policy):
        self.recorder(policy)
        policy.start()
        first = policy._thread
        policy.start()
        assert policy._thread is first

    def test_stop_ends_thread(self, policy):
        calls, _ = self.recorder(policy)
        policy.start()
        assert self.wait_until(lambda: len(calls) >= 1)
        policy.stop()
        policy._thread.join(1.0)
        assert not policy._thread.is_alive()

    def test_stop_lets_running_evaluation_finish(self, policy):
        import threading

        gate = threading.Event()
        finished = []
        calls, entered = self.recorder(policy, gate)
        inner = policy.setChargingPerPolicy

        def wrapped():
            inner()
            finished.append(True)

        policy.setChargingPerPolicy = wrapped
        policy.start()
        assert entered.wait(self.WAIT)
        policy.stop()
        gate.set()
        policy._thread.join(self.WAIT)
        assert finished == [True]
        assert len(calls) == 1

    def test_direct_evaluation_has_no_rate_limit_and_respects_stop(self, policy):
        policy.checkConditions = Mock(return_value=False)
        policy.enforcePolicy = Mock()
        policy.active_policy = "Charge Now"
        policy.setChargingPerPolicy()
        policy.setChargingPerPolicy()
        assert policy.enforcePolicy.call_count == 2
        policy.stop()
        policy.setChargingPerPolicy()
        assert policy.enforcePolicy.call_count == 2

    def test_eval_lock_serializes_direct_calls(self, policy):
        import threading

        gate = threading.Event()
        first_in = threading.Event()
        second_waiting = threading.Event()
        counter_lock = threading.Lock()
        state = {"inside": 0, "max": 0, "done": 0, "attempts": 0}
        lock = policy._evalLock

        class Recording:
            # Signals each caller reaching the lock, then takes the real one
            def __enter__(self):
                with counter_lock:
                    state["attempts"] += 1
                    if state["attempts"] == 2:
                        second_waiting.set()
                return lock.__enter__()

            def __exit__(self, *exc):
                return lock.__exit__(*exc)

        def fake():
            with counter_lock:
                state["inside"] += 1
                state["max"] = max(state["max"], state["inside"])
            first_in.set()
            gate.wait(timeout=5)
            with counter_lock:
                state["inside"] -= 1
                state["done"] += 1

        policy._evalLock = Recording()
        policy._evaluate = fake
        threads = [
            threading.Thread(target=policy.setChargingPerPolicy, daemon=True)
            for _ in range(2)
        ]
        for t in threads:
            t.start()
        assert first_in.wait(timeout=self.WAIT)
        assert second_waiting.wait(timeout=self.WAIT)
        with counter_lock:
            assert state["inside"] == 1
        gate.set()
        for t in threads:
            t.join(timeout=self.WAIT)
            assert not t.is_alive()
        assert state["max"] == 1
        assert state["done"] == 2


class TestPolicyIntervalConfig:
    """policyCheckInterval from config is sanitised before the thread uses it."""

    def make(self, value):
        from TWCManager.Policy.Policy import Policy

        master = Mock()
        master.config = {
            "config": {},
            "policy": {"engine": {"policyCheckInterval": value}},
        }
        master.settings = {}
        master.getModuleByName = Mock(return_value=Mock())
        master.getModulesByType = Mock(return_value=[])
        return Policy(master)

    def test_numeric_string_is_coerced(self):
        assert self.make("45").policyCheckInterval == 45.0

    def test_non_numeric_logs_error_and_uses_default(self):
        with patch("TWCManager.Policy.Policy.logger") as log:
            p = self.make("bogus")
        assert p.policyCheckInterval == 30
        assert log.error.called

    def test_negative_is_clamped(self):
        with patch("TWCManager.Policy.Policy.logger") as log:
            p = self.make(-5)
        assert p.policyCheckInterval == 1.0
        assert log.warning.called

    @pytest.mark.parametrize("value", ["inf", 1e10])
    def test_huge_is_capped_to_timeout_max(self, value):
        import threading

        with patch("TWCManager.Policy.Policy.logger") as log:
            p = self.make(value)
        assert p.policyCheckInterval == threading.TIMEOUT_MAX
        assert log.warning.called


def _entry(name, **extra):
    return dict(name=name, match=["none"], condition=["eq"], value=[1], **extra)


def _policy(monkeypatch, config):
    from TWCManager.Policy.Policy import Policy

    master = Mock()
    master.config = {"config": {}, "policy": config}
    master.settings = {}
    master.getModulesByType = Mock(return_value=[])
    return Policy(master)


@pytest.mark.parametrize(
    "config, expected",
    [
        (
            {"extend": {"emergency": [_entry("Grid Offline")], "before": [_entry("Storm Watch")]}},
            {"Grid Offline": True, "Charge Now": True, "Storm Watch": False,
             "Scheduled Charging": False, "Non Scheduled Charging": False},
        ),
        # the owner's form: an empty override list means the extensions
        ({"override": [], "extend": {"emergency": [_entry("Outage")]}}, {"Outage": True}),
        ({"extend": {"emergency": [_entry("Soft", overrides_requests=False)]}}, {"Soft": False}),
        (
            {"override": [_entry("Outage"), _entry("Scheduled Charging"), _entry("Rest")]},
            {"Outage": True, "Scheduled Charging": False, "Rest": False},
        ),
        ({"override": [_entry("Outage"), _entry("Charge Now")]}, {"Outage": False, "Charge Now": True}),
    ],
)
def test_which_policies_override_requests(monkeypatch, config, expected):
    p = _policy(monkeypatch, config)
    marks = {e["name"]: bool(e.get("overrides_requests")) for e in p.charge_policy}
    assert {k: marks[k] for k in expected} == expected


def test_default_policies_stay_defaults_on_the_policy_page(monkeypatch):
    # The Policy page tells a replaced list by no entry equalling a default
    from TWCManager.Control.Views import policyLayout

    p = _policy(monkeypatch, {})
    assert "Custom" not in {b.get("category") for b in policyLayout(p)}


def test_an_overriding_policy_tells_requests_it_blocks(monkeypatch):
    p = _policy(monkeypatch, {"extend": {"emergency": [_entry("Grid Offline")]}})
    update = p.master.chargeRequests.update
    p.enforcePolicy(p.getPolicyByName("Grid Offline"))
    p.enforcePolicy(p.getPolicyByName("Non Scheduled Charging"))
    assert [c.args[1] for c in update.call_args_list] == ["Grid Offline", None]


def test_a_failing_request_pass_still_enforces_the_policy_limit(monkeypatch):
    # Departure restores ride on setPolicyLimit: one bad pass must not stop them
    p = _policy(monkeypatch, {})
    p.master.chargeRequests.update.side_effect = RuntimeError("registry")
    p.enforcePolicy(p.getPolicyByName("Non Scheduled Charging"))
    assert p.master.chargeRequests.drop.called and p.master.setPolicyLimit.called
