"""
Unit tests for TWCManager HASS (Home Assistant) EMS module.

Tests Home Assistant energy management system integration.
"""

from unittest.mock import Mock

import pytest
import requests


def make_hass(**settings):
    from TWCManager.EMS.HASS import HASS

    section = {
        "enabled": True,
        "serverIP": "192.168.1.100",
        "serverPort": "8123",
        "useHttps": False,
        "apiKey": "test_key",
        "hassEntityConsumption": "sensor.consumption",
        "hassEntityGeneration": "sensor.generation",
    }
    section.update(settings)
    master = Mock()
    master.config = {"config": {}, "sources": {"HASS": section}}
    return HASS(master), master


class TestHASSInitialization:
    @pytest.mark.parametrize(
        "settings",
        [
            {"enabled": False},
            {"serverIP": None},
            {"serverPort": "0"},
        ],
        ids=["disabled", "no-ip", "port-zero"],
    )
    def test_unloads_when_disabled_or_misconfigured(self, settings):
        _, master = make_hass(**settings)

        master.releaseModule.assert_called_once()


class TestHASSDataRetrieval:
    @pytest.mark.parametrize("getter", ["getConsumption", "getGeneration"])
    def test_disabled_returns_zero(self, getter):
        hass, _ = make_hass()
        hass.status = False

        assert getattr(hass, getter)() == 0

    @pytest.mark.parametrize(
        "use_https,url",
        [
            (False, "http://192.168.1.100:8123/api/states/sensor.consumption"),
            (True, "https://192.168.1.100:8123/api/states/sensor.consumption"),
        ],
    )
    def test_api_request_url_and_auth(self, requests_mock, use_https, url):
        hass, _ = make_hass(useHttps=use_https)
        requests_mock.get(url, json={"state": "1500"})

        assert hass.getAPIValue("sensor.consumption") == "1500"
        assert requests_mock.last_request.headers["Authorization"] == "Bearer test_key"

    def test_update_reads_both_entities(self, requests_mock):
        hass, _ = make_hass()
        base = "http://192.168.1.100:8123/api/states/"
        requests_mock.get(base + "sensor.consumption", json={"state": "1500.5"})
        requests_mock.get(base + "sensor.generation", json={"state": "2500"})

        assert hass.getConsumption() == 1500.5
        assert hass.getGeneration() == 2500.0

    def test_fetch_failure_keeps_cached_values_and_refetches(self, requests_mock):
        hass, _ = make_hass()
        hass.consumedW = 1500
        requests_mock.get(
            "http://192.168.1.100:8123/api/states/sensor.consumption",
            exc=requests.exceptions.ConnectionError,
        )
        requests_mock.get(
            "http://192.168.1.100:8123/api/states/sensor.generation",
            exc=requests.exceptions.ConnectionError,
        )

        assert hass.getConsumption() == 1500
        # A failed fetch is not cached, so the next call tries again.
        assert hass.lastFetch == 0
