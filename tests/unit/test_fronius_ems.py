"""
Unit tests for TWCManager Fronius EMS module.

Tests Fronius solar inverter integration and energy data retrieval.
"""

from unittest.mock import Mock, patch

import pytest


def make_fronius(**settings):
    from TWCManager.EMS.Fronius import Fronius

    section = {"enabled": True, "serverIP": "192.168.1.100", "serverPort": "80"}
    section.update(settings)
    master = Mock()
    master.config = {"config": {}, "sources": {"Fronius": section}}
    return Fronius(master), master


class TestFroniusInitialization:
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
        _, master = make_fronius(**settings)

        master.releaseModule.assert_called_once()

    @pytest.mark.parametrize(
        "configured,expected",
        [
            ("192.168.1.100", ["192.168.1.100"]),
            (["192.168.1.100", "192.168.1.101"], ["192.168.1.100", "192.168.1.101"]),
        ],
    )
    def test_server_ip_is_normalised_to_list(self, configured, expected):
        fronius, _ = make_fronius(serverIP=configured)

        assert fronius.serverIP == expected


class TestFroniusDataRetrieval:
    @pytest.mark.parametrize("getter", ["getConsumption", "getGeneration"])
    def test_disabled_returns_zero(self, getter):
        fronius, _ = make_fronius()
        fronius.status = False

        assert getattr(fronius, getter)() == 0

    def test_consumption_is_reported_negative(self):
        fronius, _ = make_fronius()
        fronius.consumedW = 1000
        fronius.update = Mock()

        assert fronius.getConsumption() == -1000.0

    def test_generation_is_reported_positive(self):
        fronius, _ = make_fronius()
        fronius.generatedW = 2000
        fronius.update = Mock()

        assert fronius.getGeneration() == 2000.0


class TestFroniusURLConstruction:
    def test_inverter_url_uses_configured_port(self):
        fronius, _ = make_fronius(serverPort="8080")
        fronius.getInverterValue = Mock(return_value=True)

        fronius.getInverterData("192.168.1.100")

        fronius.getInverterValue.assert_called_once_with(
            "http://192.168.1.100:8080/solar_api/v1/GetInverterRealtimeData.cgi"
            "?Scope=Device&DeviceID=1&DataCollection=CommonInverterData"
        )


class TestFroniusFetchErrors:
    """A slow or unreachable inverter skips the fetch instead of raising."""

    @pytest.fixture
    def fronius(self):
        return make_fronius()[0]

    @pytest.mark.parametrize(
        "error",
        [
            "ReadTimeout",
            "ConnectionError",
        ],
    )
    def test_fetch_error_returns_false(self, fronius, error):
        import requests

        with patch(
            "TWCManager.EMS.Fronius.requests.get",
            side_effect=getattr(requests.exceptions, error)("boom"),
        ):
            assert fronius.getInverterValue("http://192.168.1.100/") is False
        assert fronius.fetchFailed is True

    def test_read_timeout_keeps_generation_readable(self, fronius):
        import requests

        with patch(
            "TWCManager.EMS.Fronius.requests.get",
            side_effect=requests.exceptions.ReadTimeout("boom"),
        ):
            assert fronius.getGeneration() == 0
            assert fronius.getConsumption() == 0
        # Not cached, so the next call fetches again.
        assert fronius.lastFetch == 0
