"""Logger names carry a category prefix: an icon, or text when icons are off."""

import pytest
from unittest.mock import Mock

from TWCManager.Logging.LoggerFactory import LoggerFactory


@pytest.fixture(autouse=True)
def restore_master():
    saved = LoggerFactory.master
    yield
    LoggerFactory.master = saved


def master_with(config):
    master = Mock()
    master.config = config
    return master


@pytest.mark.parametrize(
    "config, category, expected",
    [
        (None, "EMS", "⚡ Mod"),
        ({}, "EMS", "⚡ Mod"),
        ({"logging": {}}, "Vehicle", "🚗 Mod"),
        ({"logging": {"use_icons": True}}, "Protocol", "📡 Mod"),
        ({"logging": {"use_icons": False}}, "EMS", "[EMS] Mod"),
        ({"logging": {"use_icons": False}}, "Slave", "[Slave] Mod"),
        ({"logging": {"use_icons": True}}, "Unknown", "[Unknown] Mod"),
        ({"logging": {"use_icons": False}}, "Unknown", "[Unknown] Mod"),
    ],
)
def test_logger_name(config, category, expected):
    LoggerFactory.master = None if config is None else master_with(config)
    assert LoggerFactory.get_logger("Mod", category).name == expected
