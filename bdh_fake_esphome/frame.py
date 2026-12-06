"""ESPHome native-API plaintext framing.

A frame is ``0x00, varint(len(payload)), varint(message_type), payload``. Message types and
classes come from the installed ``aioesphomeapi`` so the fake speaks exactly what the client
expects at that version.
"""

from __future__ import annotations

import asyncio

from aioesphomeapi.core import MESSAGE_TYPE_TO_PROTO

PROTO_TO_TYPE = {cls: num for num, cls in MESSAGE_TYPE_TO_PROTO.items()}


class FrameError(Exception):
    """The peer sent something that isn't a plaintext frame (for example a noise handshake)."""


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


async def _read_varint(reader: asyncio.StreamReader) -> int:
    shift = 0
    result = 0
    while True:
        (byte,) = await reader.readexactly(1)
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result
        shift += 7
        if shift > 35:
            raise FrameError("varint too long")


def encode(message) -> bytes:
    payload = message.SerializeToString()
    return b"\x00" + _varint(len(payload)) + _varint(PROTO_TO_TYPE[type(message)]) + payload


async def read_message(reader: asyncio.StreamReader):
    """Return ``(type_number, message_or_None)``; ``None`` for a type this client version lacks."""
    (preamble,) = await reader.readexactly(1)
    if preamble != 0x00:
        raise FrameError(f"preamble {preamble:#x}: only plaintext is supported")
    length = await _read_varint(reader)
    msg_type = await _read_varint(reader)
    payload = await reader.readexactly(length) if length else b""
    cls = MESSAGE_TYPE_TO_PROTO.get(msg_type)
    if cls is None:
        return msg_type, None
    msg = cls()
    msg.MergeFromString(payload)
    return msg_type, msg
