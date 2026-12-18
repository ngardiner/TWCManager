"""
Unit tests for the Static (fixed-rate) pricing module.
"""

from unittest.mock import Mock

import pytest

from TWCManager.Pricing.StaticPricing import StaticPricing


class TestStaticPricingInit:
    @pytest.mark.parametrize(
        "pricing",
        [{"Static": {"enabled": False}}, {}],
        ids=["disabled", "unconfigured"],
    )
    def test_unloads_when_disabled_or_unconfigured(self, pricing):
        master = Mock()
        master.config = {"pricing": pricing}
        StaticPricing(master)
        master.releaseModule.assert_called_once_with(
            "lib.TWCManager.Pricing", "StaticPricing"
        )

    def test_enabled_reads_prices(self):
        master = Mock()
        master.config = {
            "pricing": {
                "Static": {
                    "enabled": True,
                    "currency": "EUR",
                    "peak": {"import": 0.42, "export": 0.11},
                }
            }
        }
        p = StaticPricing(master)
        master.releaseModule.assert_not_called()
        assert p.currency == "EUR"
        assert p.getImportPrice() == 0.42
        assert p.getExportPrice() == 0.11
        # Attribute surface used by policy "modules.StaticPricing.importPrice"
        assert p.importPrice == 0.42
        assert p.exportPrice == 0.11

    def test_missing_peak_defaults_zero(self):
        master = Mock()
        master.config = {"pricing": {"Static": {"enabled": True}}}
        p = StaticPricing(master)
        assert p.getImportPrice() == 0
        assert p.getExportPrice() == 0
