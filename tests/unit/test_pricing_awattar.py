"""
Unit tests for the aWATTar spot-market pricing module.
"""

import time
from unittest.mock import Mock, MagicMock, patch

import pytest
import requests
from TWCManager.Pricing.aWATTarPricing import aWATTarPricing

HOUR_MS = 3600 * 1000


def _master(enabled=True, cheapWindow=None):
    cfg = {"enabled": enabled}
    if cheapWindow:
        cfg["cheapWindow"] = cheapWindow
    return Mock(config={"pricing": {"aWATTar": cfg}})


def _marketdata(prices, slotMs=HOUR_MS, startMs=None):
    # Slots as the API sends them, the first one holding now
    if startMs is None:
        startMs = int(time.time() * 1000) // slotMs * slotMs
    return {
        "object": "list",
        "data": [
            {
                "start_timestamp": startMs + i * slotMs,
                "end_timestamp": startMs + (i + 1) * slotMs,
                "marketprice": price,
                "unit": "Eur/MWh",
            }
            for i, price in enumerate(prices)
        ],
    }


def _respond(mock_requests, body):
    resp = MagicMock()
    resp.json.return_value = body
    resp.raise_for_status.return_value = None
    mock_requests.get.return_value = resp


class TestAwattarInit:
    def test_init_disabled(self):
        master = _master(enabled=False)
        aWATTarPricing(master)
        master.releaseModule.assert_called_once_with(
            "lib.TWCManager.Pricing", "aWATTarPricing"
        )

    def test_init_enabled(self):
        master = _master(enabled=True)
        p = aWATTarPricing(master)
        master.releaseModule.assert_not_called()
        assert p.status is True
        assert p.getCapabilities("AdvancePricing") is True
        assert p.getCapabilities("Forecasting") is True


class TestAwattarUpdate:
    @patch("TWCManager.Pricing.aWATTarPricing.requests")
    def test_mwh_converted_to_kwh(self, mock_requests):
        _respond(mock_requests, _marketdata([120.0]))

        p = aWATTarPricing(_master())
        assert p.getImportPrice() == 0.12  # 120 EUR/MWh -> 0.12 EUR/kWh

    @patch("TWCManager.Pricing.aWATTarPricing.requests")
    def test_cache_prevents_second_fetch(self, mock_requests):
        _respond(mock_requests, _marketdata([90.0]))

        p = aWATTarPricing(_master())
        p.getImportPrice()
        p.getImportPrice()
        assert mock_requests.get.call_count == 1  # second call served from cache

    @patch("TWCManager.Pricing.aWATTarPricing.requests")
    def test_connection_error_is_safe(self, mock_requests):
        class ConnErr(Exception):
            pass

        mock_requests.exceptions.ConnectionError = ConnErr
        mock_requests.exceptions.Timeout = requests.exceptions.Timeout
        mock_requests.exceptions.HTTPError = Exception
        mock_requests.get.side_effect = ConnErr("down")

        p = aWATTarPricing(_master())
        # No data ever fetched -> falls back to the default 0, no exception
        assert p.getImportPrice() == 0
        assert p.fetchFailed is True

    @patch("TWCManager.Pricing.aWATTarPricing.time.monotonic")
    @patch("TWCManager.Pricing.aWATTarPricing.requests.get")
    def test_failed_attempt_is_throttled(self, get, clock):
        clock.return_value = 0
        get.side_effect = requests.exceptions.Timeout("down")
        p = aWATTarPricing(_master())
        p.updateForecast()
        clock.return_value = 899
        assert p.getImportPrice() == 0
        assert p.fetchFailed
        get.assert_called_once()
        clock.return_value = 900
        p.updateForecast()
        assert get.call_count == 2

    @patch("TWCManager.Pricing.aWATTarPricing.requests.get")
    def test_refresh_already_in_flight_serves_cache(self, get):
        p = aWATTarPricing(_master())
        response = Mock()
        response.json.return_value = _marketdata([90])

        def fetch(*args, **kwargs):
            assert p.getPriceForecast() == []
            return response

        get.side_effect = fetch
        assert p.getImportPrice() == 0.09
        get.assert_called_once()


class TestAwattarForecast:
    @patch("TWCManager.Pricing.aWATTarPricing.requests")
    def test_fractional_hour_rejected_for_hourly_tariffs(self, mock_requests, caplog):
        _respond(mock_requests, _marketdata([10, 20]))
        p = aWATTarPricing(_master(cheapWindow={"hours": 1.5}))
        with pytest.raises(ValueError, match="60-minute tariff slots"):
            p.getCheapestWindow(1.5)
        assert p.cheapWindowActive == 0
        assert p.cheapWindowActive == 0
        assert caplog.text.count("60-minute tariff slots") == 1

    @patch("TWCManager.Pricing.aWATTarPricing.requests")
    def test_forecast_from_marketdata(self, mock_requests):
        _respond(mock_requests, _marketdata([100.0, 50.0, 20.0, 80.0]))
        p = aWATTarPricing(_master())
        fc = p.getPriceForecast(24)
        assert [e["importPrice"] for e in fc] == [0.1, 0.05, 0.02, 0.08]
        assert p.slotMinutes == 60
        assert p.forecastMinPrice == 0.02 and p.forecastMaxPrice == 0.1
        assert mock_requests.get.call_count == 1

    @patch("TWCManager.Pricing.aWATTarPricing.requests")
    def test_cheap_window_over_hourly_slots(self, mock_requests):
        # The cheapest 2 hours start now, so the window is active
        _respond(mock_requests, _marketdata([10.0, 10.0, 90.0, 90.0]))
        p = aWATTarPricing(_master(cheapWindow={"hours": 2}))
        p.updateForecast()
        best = p.getCheapestWindow(2)
        assert best["avgPrice"] == 0.01
        assert p.cheapWindowActive == 1

    @patch("TWCManager.Pricing.aWATTarPricing.requests")
    def test_quarter_hour_slots(self, mock_requests):
        _respond(
            mock_requests, _marketdata([90.0] * 4 + [10.0] * 4, slotMs=HOUR_MS // 4)
        )
        p = aWATTarPricing(_master())
        p.updateForecast()
        assert p.slotMinutes == 15
        assert p.getCheapestWindow(1)["avgPrice"] == 0.01

    @patch("TWCManager.Pricing.aWATTarPricing.requests")
    def test_past_slots_left_out(self, mock_requests):
        start = int(time.time() * 1000) // HOUR_MS * HOUR_MS - 2 * HOUR_MS
        _respond(mock_requests, _marketdata([1.0, 2.0, 30.0, 40.0], startMs=start))
        p = aWATTarPricing(_master())
        assert p.getImportPrice() == 0.03
        assert len(p.getPriceForecast(24)) == 2

    @patch("TWCManager.Pricing.aWATTarPricing.requests")
    @patch("TWCManager.Pricing.aWATTarPricing.time.time")
    def test_cached_price_and_forecast_roll_over_together(self, clock, mock_requests):
        start = 1_800_000_000
        clock.return_value = start + 3599
        _respond(mock_requests, _marketdata([10, 40, 90], startMs=start * 1000))
        p = aWATTarPricing(_master(cheapWindow={"hours": 1}))
        assert p.getImportPrice() == 0.01
        clock.return_value = start + 3600
        assert p.getImportPrice() == 0.04
        assert p.forecastMinPrice == 0.04
        assert p.getCheapestWindow(1)["avgPrice"] == 0.04
        assert p.cheapWindowActive == 1
        assert [e["importPrice"] for e in p.getPriceForecast()] == [0.04, 0.09]
        mock_requests.get.assert_called_once()

    @patch("TWCManager.Pricing.aWATTarPricing.requests")
    @patch("TWCManager.Pricing.aWATTarPricing.time.time")
    def test_filtering_expired_slots_does_not_interrupt_active_window(
        self, clock, mock_requests
    ):
        start = 1_800_000_000
        clock.return_value = start + 3599
        _respond(mock_requests, _marketdata([10, 20, 90], startMs=start * 1000))
        p = aWATTarPricing(_master(cheapWindow={"hours": 2}))
        p.updateForecast()
        active_start = p.cheapWindowStart
        clock.return_value = start + 3600
        assert p.cheapWindowActive == 1
        assert p.cheapWindowStart == active_start
        assert p.forecastMinPrice == 0.02
