"""
TWC RS485 framing: message bodies (TWCProtocol), the checksum, SLIP-style
escaping and C0 delimiters added on send (RS485), unescaping on receive
(unescape_msg in the launcher), and parsing of master messages.

Every expected frame is worked out by hand. The checksum is the low byte of
the sum of every body byte after the first.
"""

import ast
import logging
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import serial

from TWCManager.Interface.RS485 import RS485
from TWCManager.LoggingLevels import initialize_logging_levels
from TWCManager.Protocol.TWCProtocol import TWCProtocol

_LIB_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "lib"))

US = bytearray(b"\x77\x77")  # TWCManager's own TWCID
SLAVE = bytearray(b"\x12\x34")


def master(protocolVersion=2):
    # What createMessage reads from TWCMaster, typed as TWCMaster holds it
    return SimpleNamespace(
        protocolVersion=protocolVersion,
        TWCID=US,
        masterTWCID="",
        getSlaveTWCs=lambda: [SimpleNamespace(TWCID=SLAVE)],
        lastTWCResponseMsg=bytearray(),
        hex_str=lambda ba: " ".join("{:02X}".format(c) for c in ba),
    )


@pytest.mark.parametrize(
    "version, packet, body",
    [
        (
            1,
            {"Command": "GetFirmwareVersion", "SenderID": US, "RecieverID": SLAVE},
            b"\xfb\x1b\x77\x77\x12\x34\x00\x00\xa0\x00\x00\x00\x00",
        ),
        (
            2,
            {"Command": "GetFirmwareVersion", "SenderID": US, "RecieverID": SLAVE},
            b"\xfb\x1b\x77\x77\x12\x34\x00\x00\xa0\x00\x00\x00\x00\x00\x00",
        ),
        (
            1,
            {
                "Command": "SlaveHeartbeat",
                "SenderID": SLAVE,
                "RecieverID": US,
                "HeartbeatData": bytearray(b"\x01\x0c\x80\x0c\x80\x00\x00"),
            },
            b"\xfd\xe0\x12\x34\x77\x77\x01\x0c\x80\x0c\x80\x00\x00",
        ),
        (
            2,
            {
                "Command": "SlaveHeartbeat",
                "SenderID": SLAVE,
                "RecieverID": US,
                "HeartbeatData": bytearray(b"\x01\x0c\x80\x0c\x80\x00\x00"),
            },
            b"\xfd\xe0\x12\x34\x77\x77\x01\x0c\x80\x0c\x80\x00\x00\x00\x00",
        ),
        (
            2,
            {"Command": "SlaveHeartbeat", "SenderID": SLAVE, "RecieverID": US},
            b"\xfd\xe0\x12\x34\x77\x77\x00\x00\xa0\x00\x00\x00\x00\x00\x00",
        ),
        (
            1,
            {
                "Command": "SlaveLinkready",
                "SenderID": SLAVE,
                "Sign": bytearray(b"\x77"),
                "Amps": bytearray(b"\x0c\x80"),
            },
            b"\xfd\xe2\x12\x34\x77\x0c\x80\x00\x00\x00\x00\x00\x00",
        ),
        (
            2,
            {
                "Command": "SlaveLinkready",
                "SenderID": SLAVE,
                "Sign": bytearray(b"\x77"),
                "Amps": bytearray(b"\x0c\x80"),
            },
            b"\xfd\xe2\x12\x34\x77\x0c\x80\x00\x00\x00\x00\x00\x00\x00\x00",
        ),
        pytest.param(
            2,
            {"Command": "GetFirmwareVersion"},
            b"\xfb\x1b\x77\x77\x12\x34\x00\x00\xa0\x00\x00\x00\x00\x00\x00",
            marks=pytest.mark.xfail(
                strict=True,
                reason="IDs the debug page leaves out are filled from "
                "str(masterTWCID) and str(slave.TWCID), giving b'' and "
                "b\"bytearray(b'\\x124')\" instead of the raw TWCIDs",
            ),
            id="debug-page-auto-filled-ids",
        ),
    ],
)
def test_createMessage_body(version, packet, body):
    assert TWCProtocol(master(version)).createMessage(packet) == body


@pytest.mark.parametrize("command", ["fc19", "FC1A", "fbe8"])
def test_custom_commands_that_can_brick_or_crash_a_TWC_are_not_built(command):
    m = master()
    packet = {"Command": "Custom", "CustomCommand": command}
    assert TWCProtocol(m).createMessage(packet) is None
    assert m.lastTWCResponseMsg.startswith(b"Command blocked")


# body as createMessage builds it, its checksum, and the bytes on the wire
FRAMES = [
    pytest.param(
        b"\xfb\x1b\x77\x77\x12\x34\x00\x00\xa0\x00\x00\x00\x00",
        0xEF,  # 1B+77+77+12+34+A0 = 0x1EF; the leading FB is not summed
        b"\xc0\xfb\x1b\x77\x77\x12\x34\x00\x00\xa0\x00\x00\x00\x00\xef\xc0",
        id="v1-firmware-request",
    ),
    pytest.param(
        b"\xfb\x1b\x77\x77\x12\x05\x00\x00\xa0\x00\x00\x00\x00\x00\x00",
        0xC0,  # 1B+77+77+12+05+A0 = 0x1C0
        b"\xc0\xfb\x1b\x77\x77\x12\x05\x00\x00\xa0\x00\x00\x00\x00\x00\x00"
        b"\xdb\xdc\xc0",
        id="checksum-is-C0",
    ),
    pytest.param(
        b"\xfb\x1b\x77\x77\x12\x20\x00\x00\xa0\x00\x00\x00\x00\x00\x00",
        0xDB,  # 1B+77+77+12+20+A0 = 0x1DB
        b"\xc0\xfb\x1b\x77\x77\x12\x20\x00\x00\xa0\x00\x00\x00\x00\x00\x00"
        b"\xdb\xdd\xc0",
        id="checksum-is-DB",
    ),
    pytest.param(
        # Slave DBDC reporting 32.64 A (0x0CC0): a literal DB DC must survive
        b"\xfd\xe0\xdb\xdc\x77\x77\x01\x0c\x80\x0c\xc0\x00\x00\x00\x00",
        0xDE,  # E0+DB+DC+77+77+01+0C+80+0C+C0 = 0x4DE
        b"\xc0\xfd\xe0\xdb\xdd\xdc\x77\x77\x01\x0c\x80\x0c\xdb\xdc"
        b"\x00\x00\x00\x00\xde\xc0",
        id="payload-has-DB-DC-and-C0",
    ),
]


@pytest.mark.parametrize("body, checksum, wire", FRAMES)
def test_RS485_send_frames_the_body(body, checksum, wire):
    initialize_logging_levels()
    written = []
    port = SimpleNamespace(write=written.append)
    m = master()
    m.config = {"config": {}, "interface": {"RS485": {"port": "/dev/ttyUSB0"}}}
    with patch.object(serial, "serial_for_url", return_value=port):
        link = RS485(m)
    link.send(bytearray(body))
    assert written == [wire]


def _unescape_msg():
    # TWCManager.py runs at import: compile just this function from its source
    path = os.path.join(_LIB_DIR, "TWCManager", "TWCManager.py")
    with open(path) as f:
        tree = ast.parse(f.read())
    fn = next(
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "unescape_msg"
    )
    ns = {"logger": logging.getLogger("test_protocol")}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), path, "exec"), ns)
    return ns["unescape_msg"]


@pytest.mark.parametrize("body, checksum, wire", FRAMES)
def test_unescape_msg_recovers_body_and_checksum(body, checksum, wire):
    assert _unescape_msg()(bytearray(wire), len(wire)) == body + bytes([checksum])


# Dummy parses what TWCManager hands its send(), so bodies carry no checksum
@pytest.mark.parametrize(
    "body, want",
    [
        (
            b"\xfc\xe1\x77\x77\x05\x00\x00\x00\x00\x00\x00\x00\x00",
            {"Command": "MasterLinkready1", "SenderID": b"\x77\x77"},
        ),
        (
            # 0A is a newline: IDs and data are arbitrary bytes
            b"\xfb\xe2\x0a\x0d\x05\x00\x00\x00\x00\x00\x00\x00\x00",
            {"Command": "MasterLinkready2", "SenderID": b"\x0a\x0d"},
        ),
        (
            b"\xfb\xe0\x77\x77\x12\x0a\x09\x0c\x80\x00\x00\x00\x00\x00\x00",
            {
                "Command": "MasterHeartbeat",
                "SenderID": b"\x77\x77",
                "RecieverID": b"\x12\x0a",
                "HeartbeatData": b"\x09\x0c\x80\x00\x00\x00\x00",
            },
        ),
        (
            # A slave's heartbeat is not one from the master
            b"\xfd\xe0\x12\x34\x77\x77\x01\x0c\x80\x0c\x80\x00\x00\x00\x00",
            {"Command": None, "Match": False},
        ),
    ],
)
def test_parseMessage(body, want):
    packet = TWCProtocol(master()).parseMessage(bytearray(body))
    got = {k: packet.get(k) for k in want}
    if "HeartbeatData" in got:
        # Dummy reads the command and amps; the trailing pad is no contract
        got["HeartbeatData"] = got["HeartbeatData"][:7]
    assert got == want
