"""
Unit tests for the Amber Electric pricing module.
"""

import re
from datetime import datetime, timezone, timedelta
from unittest.mock import Mock

import pytest
import requests

from TWCManager.Pricing.AmberPricing import AmberPricing

SITES = "https://api.amber.com.au/v1/sites"
PRICES = re.compile(r"https://api\.amber\.com\.au/v1/sites/[^/]+/prices/current")


def _master(cfg):
    master = Mock()
    master.config = {"pricing": {"Amber": cfg}}
    return master


class TestAmberInit:
    @pytest.mark.parametrize(
        "cfg",
        [{"enabled": False}, {"enabled": True}],
        ids=["disabled", "no-token"],
    )
    def test_unloads_when_disabled_or_without_token(self, cfg):
        master = _master(cfg)
        p = AmberPricing(master)
        master.releaseModule.assert_called_once_with(
            "lib.TWCManager.Pricing", "AmberPricing"
        )
        assert p.status is False


class TestAmberUpdate:
    def test_current_price_parsed(self, requests_mock):
        requests_mock.get(
            PRICES,
            json=[
                {
                    "channelType": "general",
                    "startTime": "2000-01-01T00:00:00Z",
                    "endTime": "2099-01-01T00:00:00Z",
                    "perKwh": 42.0,
                    "spikeStatus": "none",
                    "descriptor": "low",
                    "renewables": 55,
                },
                {
                    "channelType": "feedIn",
                    "startTime": "2000-01-01T00:00:00Z",
                    "endTime": "2099-01-01T00:00:00Z",
                    "perKwh": -8.0,
                },
            ],
        )

        p = AmberPricing(_master({"enabled": True, "token": "abc", "siteId": "s1"}))
        assert p.getImportPrice() == 0.42  # 42 c/kWh -> 0.42 $/kWh
        assert p.getExportPrice() == 0.08  # abs(-8 c/kWh) -> 0.08
        assert p.getSpikeStatus() == "none"
        assert p.getRenewables() == 55
        assert requests_mock.last_request.headers["Authorization"] == "Bearer abc"

    def test_site_auto_discovery(self, requests_mock):
        requests_mock.get(SITES, json=[{"id": "siteX", "status": "active"}])
        requests_mock.get(
            PRICES,
            json=[
                {
                    "channelType": "general",
                    "startTime": "2000-01-01T00:00:00Z",
                    "endTime": "2099-01-01T00:00:00Z",
                    "perKwh": 30.0,
                }
            ],
        )

        p = AmberPricing(_master({"enabled": True, "token": "abc"}))
        assert p.getImportPrice() == 0.30
        assert p.siteId == "siteX"

    @pytest.mark.parametrize(
        "failure",
        [{"exc": requests.exceptions.ConnectionError}, {"status_code": 401}],
        ids=["unreachable", "unauthorized"],
    )
    def test_failed_fetch_is_flagged_not_raised(self, requests_mock, failure):
        requests_mock.get(PRICES, **failure)

        p = AmberPricing(_master({"enabled": True, "token": "abc", "siteId": "s1"}))

        assert p.getImportPrice() == 0
        assert p.fetchFailed is True


def _interval(start_dt, end_dt, perKwh, channel="general"):
    return {
        "channelType": channel,
        "startTime": start_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "endTime": end_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "perKwh": perKwh,
        "descriptor": "neutral",
        "spikeStatus": "none",
        "renewables": 40,
    }


class TestAmberForecast:
    def _forecast_response(self):
        # Build a forward series of 30-min general intervals starting now.
        # Make the block 2-4 hours out clearly the cheapest.
        now = datetime.now(timezone.utc)
        intervals = []
        for slot in range(0, 24):  # 12 hours of 30-min slots
            start = now + timedelta(minutes=30 * slot)
            end = start + timedelta(minutes=30)
            # slots 4..11 (2h..5.5h out) are cheap; rest expensive
            price = 10.0 if 4 <= slot < 12 else 40.0
            intervals.append(_interval(start, end, price))
        return intervals

    def test_forecast_parsed_and_min_max(self, requests_mock):
        requests_mock.get(PRICES, json=self._forecast_response())

        p = AmberPricing(_master({"enabled": True, "token": "abc", "siteId": "s1"}))
        fc = p.getPriceForecast(12)
        # 12 hours of 30-minute slots; timestamps are strings so the API can
        # serialise them
        assert len(fc) == 24
        assert isinstance(fc[0]["timestamp"], str)
        assert p.forecastMinPrice == 0.10
        assert p.forecastMaxPrice == 0.40

    def test_cheapest_window_found(self, requests_mock):
        requests_mock.get(PRICES, json=self._forecast_response())

        p = AmberPricing(_master({"enabled": True, "token": "abc", "siteId": "s1"}))
        best = p.getCheapestWindow(2)  # cheapest contiguous 2h block
        assert best is not None
        assert best["avgPrice"] == 0.10  # the cheap block

    def test_cheap_window_inactive_without_config(self, requests_mock):
        requests_mock.get(PRICES, json=self._forecast_response())

        # No cheapWindow configured -> cheapWindowActive stays 0 (inert)
        p = AmberPricing(_master({"enabled": True, "token": "abc", "siteId": "s1"}))
        p.updateForecast()
        assert p.cheapWindowActive == 0

    def test_cheap_window_active_now(self, requests_mock):
        # A window starting now for the next few hours; "now" is inside it.
        now = datetime.now(timezone.utc)
        intervals = []
        for slot in range(0, 24):
            start = now + timedelta(minutes=30 * slot)
            end = start + timedelta(minutes=30)
            # Cheapest block is the first 2 hours (starting now)
            price = 5.0 if slot < 4 else 50.0
            intervals.append(_interval(start, end, price))

        requests_mock.get(PRICES, json=intervals)

        # cheapWindow with no hour bounds: cheapest 2h block is right now
        p = AmberPricing(
            _master(
                {
                    "enabled": True,
                    "token": "abc",
                    "siteId": "s1",
                    "cheapWindow": {"hours": 2},
                }
            )
        )
        p.updateForecast()
        assert p.cheapWindowActive == 1


class TestAmberLatchedWindow:
    def test_window_holds_once_started(self):
        # Inside the chosen window, a later forecast whose cheapest block has
        # moved on does not move the window
        p = AmberPricing(
            _master(
                {
                    "enabled": True,
                    "token": "abc",
                    "siteId": "s1",
                    "cheapWindow": {"hours": 4},
                }
            )
        )
        now = datetime.now(timezone.utc)
        started = (now - timedelta(hours=1)).isoformat()
        p._cheapStart = started
        p.priceForecast = [
            {
                "timestamp": now + timedelta(minutes=30 * i),
                "importPrice": 0.5 if i < 4 else 0.1,
            }
            for i in range(24)
        ]
        assert p.cheapWindowStart == started
        assert p.cheapWindowActive == 1


class TestAmberForecastAttributes:
    def test_policy_reads_do_not_fetch(self, requests_mock):
        # Policy reads these on the main loop; only updateForecast fetches
        p = AmberPricing(
            _master(
                {
                    "enabled": True,
                    "token": "abc",
                    "siteId": "s1",
                    "cheapWindow": {"hours": 2},
                }
            )
        )
        assert p.cheapWindowActive == 0
        assert p.cheapWindowStart is None
        assert requests_mock.call_count == 0
