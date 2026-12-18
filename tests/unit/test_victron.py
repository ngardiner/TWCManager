from unittest.mock import MagicMock, Mock, patch

import pytest

from TWCManager.EMS.Victron import Victron


def make_client(open_ok=True, is_open=True, reading=(1000,)):
    client = MagicMock()
    client.open.return_value = open_ok
    client.is_open = is_open
    client.unit_id = 100
    client.read_input_registers.return_value = reading
    return client


def make_victron(client, **settings):
    section = {"enabled": True, "serverIP": "192.168.1.100"}
    section.update(settings)
    master = Mock()
    master.config = {"sources": {"Victron": section}}
    with patch("TWCManager.EMS.Victron.ModbusClient", return_value=client):
        return Victron(master), master


class TestVictronInit:
    @pytest.mark.parametrize(
        "settings,open_ok",
        [
            ({"enabled": False}, True),
            ({"serverIP": None}, True),
            ({}, False),
        ],
        ids=["disabled", "no-ip", "connection-failed"],
    )
    def test_unloads_when_disabled_or_unreachable(self, settings, open_ok):
        _, master = make_victron(make_client(open_ok=open_ok), **settings)

        master.releaseModule.assert_called_once_with("lib.TWCManager.EMS", "Victron")

    def test_unloads_when_not_configured(self):
        master = Mock()
        master.config = {"sources": {}}

        Victron(master)

        master.releaseModule.assert_called_once_with("lib.TWCManager.EMS", "Victron")


class TestVictronGetters:
    @pytest.mark.parametrize("getter", ["getConsumption", "getGeneration"])
    def test_disabled_returns_zero(self, getter):
        victron, _ = make_victron(make_client())
        victron.enabled = False

        assert getattr(victron, getter)() == 0

    def test_consumption_negative_generation_positive(self):
        # Three registers of 1000 W each are summed per phase set.
        victron, _ = make_victron(make_client(reading=[1000]))

        assert victron.getConsumption() == -3000.0
        assert victron.getGeneration() == 3000.0


class TestVictronReadRegisters:
    def test_sum_uses_each_registers_unit_id_and_restores_original(self):
        client = make_client()
        victron, _ = make_victron(client)
        client.read_input_registers.reset_mock()
        reads = []
        values = iter([[1000], [1500], [2000]])

        def read(address, count):
            reads.append((address, client.unit_id))
            return next(values)

        client.read_input_registers.side_effect = read

        result = victron._Victron__readRegisters([(817, 100), (818, 101), (819, 102)])

        assert result == 4500
        assert reads == [(817, 100), (818, 101), (819, 102)]
        assert client.unit_id == 100

    def test_failed_read_is_skipped(self):
        client = make_client()
        victron, _ = make_victron(client)
        client.read_input_registers.side_effect = [[1000], None, [2000]]

        result = victron._Victron__readRegisters([(817, 100), (818, 100), (819, 100)])

        assert result == 3000

    def test_closed_connection_is_reopened(self):
        client = make_client(is_open=False)
        victron, _ = make_victron(client)
        client.open.reset_mock()

        result = victron._Victron__readRegisters([(817, 100)])

        client.open.assert_called_once()
        assert result == 1000

    def test_custom_registers_are_read(self):
        client = make_client()
        victron, _ = make_victron(
            client,
            consumptionRegisters=[[820, 30], [821, 31]],
            generationRegisters=[[823, 30]],
        )
        client.read_input_registers.reset_mock()
        victron.lastUpdate = 0

        victron.getConsumption()

        addresses = [c.args[0] for c in client.read_input_registers.call_args_list]
        assert addresses == [820, 821, 823]


class TestVictronCaching:
    def test_registers_are_read_again_only_after_cache_expires(self):
        client = make_client()
        clock = [1000]
        with patch("TWCManager.EMS.Victron.time") as mock_time:
            mock_time.time.side_effect = lambda: clock[0]
            victron, _ = make_victron(client)
            client.read_input_registers.reset_mock()

            clock[0] += 5
            victron._Victron__update()
            assert client.read_input_registers.call_count == 0

            clock[0] += 6
            victron._Victron__update()
            assert client.read_input_registers.call_count == 6


class TestVictronCleanup:
    def test_destructor_closes_connection(self):
        client = make_client()
        victron, _ = make_victron(client)

        victron.__del__()

        client.close.assert_called_once()
