"""Fragmented JSON messages preserve UTF-8 boundaries and interleaved control frames."""
from __future__ import annotations

import json
import struct

import pytest

from freehand.runtime import wsclient


@pytest.mark.parametrize("size", [1, 7, 128, 1024])
def test_fragmented_json_with_interleaved_pings_and_split_unicode(size):
    expected = {"text": "你好🌏" * 1000}
    data = json.dumps(expected, ensure_ascii=False).encode()
    chunks = [data[n:n + size] for n in range(0, len(data), size)]
    wire = bytearray()
    for n, chunk in enumerate(chunks):
        opcode = 1 if n == 0 else 0
        head = opcode | (0x80 if n == len(chunks) - 1 else 0)
        wire += (bytes([head, len(chunk)]) if len(chunk) < 126
                 else struct.pack("!BBH", head, 126, len(chunk))) + chunk
        if n == 0:
            wire += b"\x89\x04ping"
    client = wsclient.WebSocket.__new__(wsclient.WebSocket)
    client._buf = bytes(wire)
    sent = []
    client._send = lambda opcode, data: sent.append((opcode, data))
    assert client.recv_json() == expected
    assert sent == [(0xA, b"ping")]
