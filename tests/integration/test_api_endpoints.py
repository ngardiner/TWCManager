"""Read and control endpoints of the live API, run against the Dummy TWC
configured in etc/twcmanager/.testconfig.json."""

import pytest


@pytest.fixture
def cancel_charge_now(api_post):
    yield
    api_post("/cancelChargeNow")


def policy_becomes(api_get, wait_for_condition, check):
    # The policy thread re-evaluates after the request returns
    wait_for_condition(
        lambda: check(api_get("/getStatus").json()["currentPolicy"]),
        timeout=10,
        message="policy did not change",
    )


def test_charge_now_round_trip(
    api_get, api_post, wait_for_condition, cancel_charge_now
):
    response = api_post(
        "/chargeNow", json={"chargeNowRate": 24, "chargeNowDuration": 3600}
    )
    assert response.json() == {"status": "success", "rate": 24, "duration": 3600}
    policy_becomes(api_get, wait_for_condition, lambda p: p == "Charge Now")
    status = api_get("/getStatus").json()
    assert status["chargeNowAmps"] == 24 and status["isGreenPolicy"] == "No"
    assert api_get("/getActivePolicyAction").json() == 1

    assert api_post("/cancelChargeNow").json() == {"status": "success"}
    # What follows depends on the hour: Track Green Energy only runs in daylight
    policy_becomes(api_get, wait_for_condition, lambda p: p != "Charge Now")
    status = api_get("/getStatus").json()
    assert "chargeNowAmps" not in status and "chargeNowTimeEnd" not in status


def test_get_slave_twcs(api_get, wait_for_condition):
    # The test config's Dummy TWC has ID "AB", bytes 41 42, and offers 80A
    wait_for_condition(
        lambda: "4142" in api_get("/getSlaveTWCs").json(),
        timeout=30,
        message="Dummy TWC did not link",
    )
    data = api_get("/getSlaveTWCs").json()
    slave = data["4142"]
    assert (slave["TWCID"], slave["maxAmps"], slave["version"]) == ("4142", 80.0, 2)
    assert data["total"]["maxAmps"] == 80.0


@pytest.mark.xfail(
    strict=True,
    reason="getConfig's scrub regex needs a trailing comma, so a password "
    "that is last in its object is sent in the clear",
)
def test_get_config_hides_secrets(api_get):
    response = api_get("/getConfig")
    assert response.json()["config"]["wiringMaxAmpsAllTWCs"] == 80
    assert '"password"' not in response.text and '"apiKey"' not in response.text


def test_get_policy_lists_the_configured_policies(api_get):
    # The test config extends the default policy with empty lists, so the
    # built-in order comes back unchanged
    response = api_get("/getPolicy")
    assert response.status_code == 200
    assert [p["name"] for p in response.json()] == [
        "Charge Now",
        "Scheduled Charging",
        "Track Green Energy",
        "Non Scheduled Charging",
        "Track Green Energy",
    ]


@pytest.mark.parametrize("command", ["/sendStartCommand", "/sendStopCommand"])
def test_send_vehicle_command(api_post, command):
    assert api_post(command).status_code == 200


@pytest.mark.parametrize("path", ["/nonexistent", "/getVehicle/5YJ3E1EA1KF000009"])
def test_unknown_get_is_404(api_get, path):
    assert api_get(path).status_code == 404


@pytest.mark.parametrize(
    "path", ["/getChargingPoints", "/getVehicles", "/getPolicyState"]
)
def test_live_page_apis(api_get, path):
    response = api_get(path)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert len(response.json()["fingerprint"]) == 12


@pytest.mark.skip(reason="Requires dynamic scenario configuration at runtime")
class TestMultiSlaveScenarios:
    """Test suite for multi-slave TWC scenarios."""
    
    def test_load_sharing_two_slaves(self, dummy_twc_scenario, api_get):
        """Test load sharing between two TWC slaves."""
        scenario = dummy_twc_scenario('multi_slave_balanced')
        
        # Verify both slaves are detected
        response = api_get('/getSlaveTWCs')
        data = response.json()
        
        assert len(data) == 2, "Should detect two TWC slaves"
    
    @pytest.mark.slow
    def test_dynamic_slave_addition(self, dummy_twc_scenario, api_get, wait_for_condition):
        """Test adding a slave dynamically during operation."""
        scenario = dummy_twc_scenario('dynamic_slave_addition')
        
        # Initially should have one slave
        response = api_get('/getSlaveTWCs')
        initial_slaves = len(response.json())
        
        # Wait for second slave to join (configured to join after 30s in scenario)
        def second_slave_joined():
            response = api_get('/getSlaveTWCs')
            return len(response.json()) > initial_slaves
        
        wait_for_condition(
            second_slave_joined,
            timeout=35,
            message="Second slave did not join"
        )
