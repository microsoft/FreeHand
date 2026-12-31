"""MCP stdio side of the private Grok Build tool bridge.

Grok starts this small process. It forwards JSON-RPC over a Unix socket to the Freehand process that owns the tool
definitions and executes them. It has no tools and no credentials of its own.
"""
from __future__ import annotations

import json
import socket
import sys


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        return 2
    path, nonce = argv[1], argv[2]
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.connect(path)
        stream = sock.makefile("r", encoding="utf-8", newline="\n")
        sock.sendall((json.dumps({"nonce": nonce}) + "\n").encode("utf-8"))
    except OSError:
        return 1
    try:
        for raw in sys.stdin:
            try:
                message = json.loads(raw)
            except ValueError:
                return 1
            if not isinstance(message, dict):
                return 1
            sock.sendall((json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
            if "id" not in message:
                continue
            line = stream.readline()
            if not line:
                return 1
            reply = json.loads(line)
            sys.stdout.write(json.dumps(reply, ensure_ascii=False, separators=(",", ":")) + "\n")
            sys.stdout.flush()
    except (OSError, ValueError):
        return 1
    finally:
        try:
            sock.close()
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
