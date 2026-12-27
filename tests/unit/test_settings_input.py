"""
Settings from the web UI, the HTTP API, MQTT and settings.json reach the
charging policy only as numbers within their range (wiringMaxAmpsAllTWCs
is 80 here); anything else is refused and changes nothing.
"""

import json
from unittest.mock import Mock

import pytest

from tests.unit.settings_helpers import make

REFUSED = object()


@pytest.mark.parametrize(
    "key, value, stored",
    [
        # Text from a form or the API is stored as the number it names
        ("nonScheduledAmpsMax", "12", 12),
        ("chargeNowAmps", 80, 80),
        ("chargeNowAmps", 81, REFUSED),
        ("chargeNowAmps", -1, REFUSED),
        ("nonScheduledAmpsMax", 12.5, REFUSED),
        ("hourResumeTrackGreenEnergy", 24, REFUSED),
        ("scheduledAmpsEndHour", 23.75, 23.75),
        ("nonScheduledAction", "x", REFUSED),
        ("webControlTheme", "../../etc", REFUSED),
        # The form's reading of "00", and a setting with no default
        ("nonScheduledAction", None, REFUSED),
        # The default stands for "unset", even out of range
        ("homeLat", 10000, 10000),
        # Settings TWCManager keeps for itself, or doesn't know
        ("consumptionOffset", "x", REFUSED),
    ],
)
def test_setting_is_stored_as_its_type_or_refused(tmp_path, key, value, stored):
    m = make(tmp_path)
    m.settings[key] = "before"
    if stored is REFUSED:
        with pytest.raises(ValueError):
            m.setSettings({key: value})
        assert m.settings[key] == "before"
    else:
        m.setSettings({key: value})
        assert m.settings[key] == stored


def test_one_refused_value_writes_none_of_them(tmp_path):
    m = make(tmp_path)
    with pytest.raises(ValueError):
        m.setSettings({"homeLat": 47.5, "homeLon": 200})
    assert m.settings["homeLat"] == 10000


def test_loaded_settings_are_clamped_or_reset_to_their_default(tmp_path):
    saved = {
        "nonScheduledAmpsMax": "100",
        "chargeNowAmps": "abc",
        "sendServerTime": "1",
    }
    (tmp_path / "settings.json").write_text(json.dumps(saved))
    m = make(tmp_path)
    m.getModulesByType = Mock(return_value=[])
    m.loadSettings()
    assert m.settings["nonScheduledAmpsMax"] == 80
    assert m.settings["chargeNowAmps"] == 0
    assert m.settings["sendServerTime"] == 1


def api(master, path, payload):
    from TWCManager.Control.HTTPControl import CreateHTTPHandlerClass

    handler = CreateHTTPHandlerClass(master)
    request = Mock()
    request.url.path = path
    request.post_data = json.dumps(payload).encode("utf-8")
    request.badRequest = lambda e: handler.badRequest(request, e)
    handler.do_API_POST(request)
    return request


BEFORE = {"chargeNowAmps": 5, "chargeNowTimeEnd": 500, "consumptionOffset": None}


@pytest.mark.parametrize(
    "path, payload, status, changed",
    [
        # Refused whole, so the running Charge Now keeps its end time
        ("/api/chargeNow", {"chargeNowRate": 81, "chargeNowDuration": 60}, 400, {}),
        (
            "/api/setSetting",
            {"setting": "chargeNowAmps", "value": 12},
            204,
            {"chargeNowAmps": 12},
        ),
        ("/api/setSetting", {"setting": "chargeNowAmps", "value": 81}, 400, {}),
        ("/api/setSetting", {"setting": "consumptionOffset", "value": "x"}, 400, {}),
        ("/api/setSetting", {"setting": "webControlTheme", "value": ["x"]}, 400, {}),
        ("/api/setScheduledChargingSettings", {"enabled": True, "amps": "x"}, 400, {}),
    ],
)
def test_api_applies_or_refuses_with_400(tmp_path, path, payload, status, changed):
    m = make(tmp_path)
    m.settings.update(chargeNowAmps=5, chargeNowTimeEnd=500)
    m.getModuleByName = Mock()
    request = api(m, path, payload)
    request.send_response.assert_called_once_with(status)
    want = {**BEFORE, **changed}
    assert {k: m.settings.get(k) for k in want} == want


def test_settings_page_writes_only_its_own_settings(tmp_path):
    from TWCManager.Control.HTTPControl import CreateHTTPHandlerClass

    m = make(tmp_path)
    m.settings["Vehicles"] = {"VIN": {}}
    fields = {"nonScheduledAmpsMax": 16, "offsetUnit": "A", "Vehicles": "x"}
    request = Mock(fields=fields, getFieldValue=fields.get)
    CreateHTTPHandlerClass(m).process_save_settings(request)
    assert m.settings["nonScheduledAmpsMax"] == 16
    assert "offsetUnit" not in m.settings
    assert m.settings["Vehicles"] == {"VIN": {}}


@pytest.mark.parametrize("resume, amps", [("xx:00", "16"), ("06:00", "81")])
def test_a_refused_schedule_form_changes_nothing(tmp_path, resume, amps):
    from TWCManager.Control.HTTPControl import CreateHTTPHandlerClass

    m = make(tmp_path)
    m.settings["Schedule"] = {"Common": {}}
    before = dict(m.settings)
    handler = CreateHTTPHandlerClass(m)
    request = Mock(
        fields={
            "resumeGreenEnergy": [resume],
            "startCommonChargeTime": ["21:00"],
            "endCommonChargeTime": ["07:00"],
            "scheduledAmpsMax": [amps],
            "enabledMondayChargeTime": ["on"],
        }
    )
    request.getFieldValue = lambda key: handler.getFieldValue(request, key)
    request.badRequest = lambda e: handler.badRequest(request, e)
    request.storeSchedule = lambda *a, **k: handler.storeSchedule(request, *a, **k)
    handler.process_save_schedule(request)
    request.send_response.assert_called_once_with(400)
    assert m.settings == before
