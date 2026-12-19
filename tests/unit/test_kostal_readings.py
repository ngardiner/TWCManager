"""Kostal readings decoded from inverter registers."""

import struct

import pytest
from unittest.mock import Mock, patch
from pyModbusTCP.client import ModbusClient

from TWCManager.EMS.Kostal import ENDIAN_BIG, ENDIAN_LITTLE, Kostal


def _words(value, byteorder):
    hi, lo = struct.unpack(">HH", struct.pack(">f", value))
    return [hi, lo] if byteorder == ENDIAN_BIG else [lo, hi]


def _inverter(byteorder, floats):
    # A real ModbusClient, so a call to its is_open property fails as it
    # would against a live inverter
    class Inverter(ModbusClient):
        @property
        def is_open(self):
            return True

        def open(self):
            return True

        def read_holding_registers(self, address, length):
            if address == 5:
                return [byteorder]
            if address in floats:
                return _words(floats[address], byteorder)
            return [0x4142] * length  # model, class and serial strings

    return Inverter


@pytest.mark.parametrize("byteorder", [ENDIAN_BIG, ENDIAN_LITTLE])
def test_consumption_and_generation_in_watts(byteorder):
    # 100: total DC power, 108: home from grid, 116: home from PV
    floats = {100: 3500.0, 108: 800.0, 116: 1200.0}
    master = Mock()
    master.config = {"sources": {"Kostal": {"enabled": True, "serverIP": "inverter"}}}
    with patch("TWCManager.EMS.Kostal.ModbusClient", _inverter(byteorder, floats)):
        kostal = Kostal(master)

    master.releaseModule.assert_not_called()
    assert kostal.getGeneration() == 3500.0
    assert kostal.getConsumption() == 2000.0
