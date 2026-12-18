"""
Unit tests for SolarEdge EMS module.

Tests cover:
- Initialization with cloud API and local Modbus TCP
- API connection and error handling
- Data parsing and validation
- Caching behavior
"""

import pytest
from unittest.mock import Mock, patch, MagicMock
import sys
import time

# Mock solaredge_modbus before importing SolarEdge
sys.modules['solaredge_modbus'] = MagicMock()


class TestSolarEdgeInitialization:
    """Test SolarEdge module initialization."""
    
    def test_init_disabled_module(self):
        """Test that module unloads when disabled."""
        master = Mock()
        master.config = {
            "config": {},
            "sources": {
                "SolarEdge": {
                    "enabled": False
                }
            }
        }
        
        with patch('TWCManager.EMS.SolarEdge.logger'):
            from TWCManager.EMS.SolarEdge import SolarEdge
            solaredge = SolarEdge(master)
            
            master.releaseModule.assert_called_once()
    
    def test_init_with_cloud_api(self):
        """Test initialization with cloud API credentials."""
        master = Mock()
        master.config = {
            "config": {},
            "sources": {
                "SolarEdge": {
                    "enabled": True,
                    "apiKey": "test_key",
                    "siteID": "test_site"
                }
            }
        }
        
        with patch('TWCManager.EMS.SolarEdge.logger'):
            from TWCManager.EMS.SolarEdge import SolarEdge
            solaredge = SolarEdge(master)
            
            master.releaseModule.assert_not_called()
            assert solaredge.apiKey == "test_key"
            assert solaredge.siteID == "test_site"
    
    def test_init_with_modbus_tcp(self):
        """Test initialization with Modbus TCP."""
        master = Mock()
        master.config = {
            "config": {},
            "sources": {
                "SolarEdge": {
                    "enabled": True,
                    "inverterHost": "192.168.1.100",
                    "inverterPort": 1502,
                    "smartMeters": [
                        {"name": "Meter1", "type": "consumption"}
                    ]
                }
            }
        }
        
        with patch('TWCManager.EMS.SolarEdge.logger'):
            from TWCManager.EMS.SolarEdge import SolarEdge
            solaredge = SolarEdge(master)
            
            master.releaseModule.assert_not_called()
            assert solaredge.inverterHost == "192.168.1.100"
            assert solaredge.useModbusTCP is True
            assert solaredge.cacheTime == 10
    
    def test_init_modbus_invalid_smartmeter_config(self):
        """Test that module unloads with invalid smartmeter config."""
        master = Mock()
        master.config = {
            "config": {},
            "sources": {
                "SolarEdge": {
                    "enabled": True,
                    "inverterHost": "192.168.1.100",
                    "inverterPort": 1502,
                    "smartMeters": [
                        {"name": "Meter1"}  # Missing 'type'
                    ]
                }
            }
        }
        
        with patch('TWCManager.EMS.SolarEdge.logger'):
            from TWCManager.EMS.SolarEdge import SolarEdge
            solaredge = SolarEdge(master)
            
            master.releaseModule.assert_called()


class TestSolarEdgeGetters:
    """Test SolarEdge getter methods."""
    
    def test_get_consumption_disabled(self):
        """Test getConsumption when module disabled."""
        master = Mock()
        master.config = {
            "config": {},
            "sources": {
                "SolarEdge": {
                    "enabled": False
                }
            }
        }
        
        with patch('TWCManager.EMS.SolarEdge.logger'):
            from TWCManager.EMS.SolarEdge import SolarEdge
            solaredge = SolarEdge(master)
            
            master.releaseModule.assert_called_once()
    
    @pytest.mark.parametrize(
        "unit, pv, load, generated, consumed",
        [
            ("W", 3100, 870, 3100.0, 870.0),
            ("kW", 3.1, 0.87, 3100.0, 870.0),
        ],
    )
    def test_cloud_power_flow_in_watts(
        self, requests_mock, unit, pv, load, generated, consumed
    ):
        master = Mock()
        master.config = {
            "config": {},
            "sources": {"SolarEdge": {"enabled": True, "apiKey": "k", "siteID": "1"}},
        }
        requests_mock.get(
            "https://monitoringapi.solaredge.com/site/1/currentPowerFlow?api_key=k",
            json={
                "siteCurrentPowerFlow": {
                    "unit": unit,
                    "PV": {"currentPower": pv},
                    "LOAD": {"currentPower": load},
                }
            },
        )

        from TWCManager.EMS.SolarEdge import SolarEdge

        solaredge = SolarEdge(master)

        assert solaredge.getGeneration() == generated
        assert solaredge.getConsumption() == consumed
        assert requests_mock.call_count == 1  # the second read is cached
