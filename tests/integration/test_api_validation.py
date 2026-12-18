"""What each POST endpoint accepts and rejects, against the live API.

One row per branch of the handlers in HTTPControl.do_API_POST. Rows that
are accepted change settings, so they use values the rest of the suite
doesn't depend on, and each row is undone after it runs.
"""

import pytest

BAD_JSON = "{not json"
ARRAY = "[1, 2]"

ROWS = [
    # Bodies that aren't a JSON object, on every endpoint that parses one
    *[
        (endpoint, raw, None, 400)
        for endpoint in (
            "/chargeNow",
            "/setLatLon",
            "/setConsumptionOffset",
            "/addConsumptionOffset",
            "/deleteConsumptionOffset",
            "/setPolicy",
            "/sendDebugCommand",
        )
        for raw in (BAD_JSON, ARRAY)
    ],
    # chargeNow: rate and duration are coerced with int() and must be > 0
    ("/chargeNow", None, {}, 400),
    ("/chargeNow", None, {"chargeNowDuration": 3600}, 400),
    ("/chargeNow", None, {"chargeNowRate": 32}, 400),
    ("/chargeNow", None, {"chargeNowRate": 0, "chargeNowDuration": 3600}, 400),
    ("/chargeNow", None, {"chargeNowRate": -1, "chargeNowDuration": 3600}, 400),
    ("/chargeNow", None, {"chargeNowRate": 32, "chargeNowDuration": 0}, 400),
    ("/chargeNow", None, {"chargeNowRate": 32, "chargeNowDuration": -1}, 400),
    ("/chargeNow", None, {"chargeNowRate": "abc", "chargeNowDuration": 3600}, 400),
    ("/chargeNow", None, {"chargeNowRate": None, "chargeNowDuration": 3600}, 400),
    ("/chargeNow", None, {"chargeNowRate": [32], "chargeNowDuration": 3600}, 400),
    ("/chargeNow", None, {"chargeNowRate": 32, "chargeNowDuration": "abc"}, 400),
    ("/chargeNow", None, {"chargeNowRate": 1, "chargeNowDuration": 1}, 200),
    ("/chargeNow", None, {"chargeNowRate": "32", "chargeNowDuration": "3600"}, 200),
    # setLatLon: both required, numeric, and in range (inclusive)
    ("/setLatLon", None, {"lon": 0}, 400),
    ("/setLatLon", None, {"lat": 0}, 400),
    ("/setLatLon", None, {"lat": None, "lon": 0}, 400),
    ("/setLatLon", None, {"lat": "abc", "lon": 0}, 400),
    ("/setLatLon", None, {"lat": 90.0001, "lon": 0}, 400),
    ("/setLatLon", None, {"lat": -90.0001, "lon": 0}, 400),
    ("/setLatLon", None, {"lat": 0, "lon": 180.0001}, 400),
    ("/setLatLon", None, {"lat": 0, "lon": -180.0001}, 400),
    ("/setLatLon", None, {"lat": 90, "lon": 180}, 204),
    ("/setLatLon", None, {"lat": "-90", "lon": "-180"}, 204),
    # setConsumptionOffset: "offset" is required and must be a number
    ("/setConsumptionOffset", None, {}, 400),
    ("/setConsumptionOffset", None, {"offset": None}, 400),
    ("/setConsumptionOffset", None, {"offset": "abc"}, 400),
    ("/setConsumptionOffset", None, {"offset": [1]}, 400),
    ("/setConsumptionOffset", None, {"offset": 0}, 204),
    ("/setConsumptionOffset", None, {"offset": "0"}, 204),
    # addConsumptionOffset: a safe name under 32 characters, a non-zero
    # value, and a unit of A or W
    (
        "/addConsumptionOffset",
        None,
        {"offsetName": "x", "offsetValue": 5, "offsetUnit": "V"},
        400,
    ),
    (
        "/addConsumptionOffset",
        None,
        {"offsetName": "x", "offsetValue": 0, "offsetUnit": "A"},
        400,
    ),
    (
        "/addConsumptionOffset",
        None,
        {"offsetName": "x" * 32, "offsetValue": 5, "offsetUnit": "A"},
        400,
    ),
    (
        "/addConsumptionOffset",
        None,
        {"offsetName": "<script>", "offsetValue": 5, "offsetUnit": "A"},
        400,
    ),
    (
        "/addConsumptionOffset",
        None,
        {"offsetName": "../etc", "offsetValue": 5, "offsetUnit": "W"},
        400,
    ),
    pytest.param(
        "/addConsumptionOffset",
        None,
        {"offsetValue": 5, "offsetUnit": "A"},
        400,
        marks=pytest.mark.xfail(
            strict=True, reason="a missing name is stored as 'None'"
        ),
    ),
    pytest.param(
        "/addConsumptionOffset",
        None,
        {"offsetName": "x", "offsetValue": "abc", "offsetUnit": "A"},
        400,
        marks=pytest.mark.xfail(
            strict=True, reason="float() raises and the connection drops"
        ),
    ),
    # deleteConsumptionOffset: a string name that exists
    ("/deleteConsumptionOffset", None, {}, 400),
    ("/deleteConsumptionOffset", None, {"offsetName": ""}, 400),
    ("/deleteConsumptionOffset", None, {"offsetName": 123}, 400),
    ("/deleteConsumptionOffset", None, {"offsetName": "neverAdded"}, 404),
    # setPolicy: a non-empty string naming a configured policy
    ("/setPolicy", None, {}, 400),
    ("/setPolicy", None, {"policy": None}, 400),
    ("/setPolicy", None, {"policy": 123}, 400),
    ("/setPolicy", None, {"policy": "   "}, 400),
    ("/setPolicy", None, {"policy": "No Such Policy"}, 400),
    # sendDebugCommand: a string command, and customCommand for Custom
    ("/sendDebugCommand", None, {}, 400),
    ("/sendDebugCommand", None, {"commandName": 123}, 400),
    ("/sendDebugCommand", None, {"commandName": "Custom"}, 400),
    # No body needed
    ("/saveSettings", None, None, 204),
    ("/noSuchEndpoint", None, {}, 404),
]


@pytest.fixture
def restore(api_post):
    yield
    api_post("/cancelChargeNow")
    # The nameless addConsumptionOffset row stores an offset named "None"
    api_post("/deleteConsumptionOffset", json={"offsetName": "None"})


@pytest.mark.parametrize("endpoint, raw, payload, status", ROWS)
def test_post_status(api_post, restore, endpoint, raw, payload, status):
    if raw is not None:
        response = api_post(
            endpoint, data=raw, headers={"Content-Type": "application/json"}
        )
    else:
        response = api_post(endpoint, json=payload)
    assert response.status_code == status


def test_consumption_offset_round_trip(api_post, api_get):
    offset = {"offsetName": "roundTrip", "offsetValue": 2.5, "offsetUnit": "W"}

    assert api_post("/addConsumptionOffset", json=offset).json() == {
        "status": "success",
        **offset,
    }
    assert api_get("/getConsumptionOffsets").json()["roundTrip"] == {
        "value": 2.5,
        "unit": "W",
    }

    assert (
        api_post(
            "/deleteConsumptionOffset", json={"offsetName": "roundTrip"}
        ).status_code
        == 200
    )
    assert "roundTrip" not in api_get("/getConsumptionOffsets").json()
    assert (
        api_post(
            "/deleteConsumptionOffset", json={"offsetName": "roundTrip"}
        ).status_code
        == 404
    )
