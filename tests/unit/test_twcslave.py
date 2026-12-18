"""
Unit tests for TWCManager TWCSlave module.
"""

import pytest
from unittest.mock import Mock


@pytest.mark.parametrize(
    "protocol, state, ampsMax, offered, payload",
    [
        # State 08 needs the offer resent even when the max already matches
        (2, 0x08, 47, 47, [0x09, 0x12, 0x5C, 0, 0, 0, 0, 0, 0]),
        (2, 0x01, 47, 47, [0, 0, 0, 0, 0, 0, 0, 0, 0]),
        (2, 0x03, 47, 32, [0x09, 0x0C, 0x80, 0, 0, 0, 0, 0, 0]),
        (1, 0x08, 32, 32, [0x05, 0x0C, 0x80, 0, 0, 0, 0, 0, 0]),
        # 0 A is always sent, so the relay doesn't chatter between 01 and 03
        (2, 0x01, 0, 0, [0x09, 0, 0, 0, 0, 0, 0, 0, 0]),
    ],
)
def test_amps_heartbeat(protocol, state, ampsMax, offered, payload):
    from TWCManager.TWCSlave import TWCSlave

    slave = TWCSlave(bytearray(b"AB"), 80, {"config": {}}, Mock())
    slave.protocolVersion = protocol
    slave.reportedState = state
    slave.reportedAmpsMax = ampsMax
    assert slave._amps_heartbeat(offered) == bytearray(payload)
