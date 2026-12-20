"""TCP setup shared by the standard library HTTP and WebSocket transports."""
from __future__ import annotations

import errno
import os
import selectors
import socket
import time
from collections import deque
from typing import Callable


_PENDING = {errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY, errno.EINTR}
if hasattr(errno, "WSAEWOULDBLOCK"):
    _PENDING.add(errno.WSAEWOULDBLOCK)


def connect_tcp(address: tuple[str, int], timeout: float, source_address: tuple[str, int] | None = None,
                *, check_cancel: Callable[[], None] | None = None) -> socket.socket:
    """Stagger TCP attempts after DNS. Only the winning socket reaches TLS or the request writer."""
    if not isinstance(timeout, (int, float)) or timeout <= 0 or source_address:
        return socket.create_connection(address, timeout, source_address)
    targets = deque(socket.getaddrinfo(*address, type=socket.SOCK_STREAM))
    deadline = time.monotonic() + timeout
    next_try = 0.0
    pending: set[socket.socket] = set()
    error = OSError("getaddrinfo returned no addresses")
    with selectors.DefaultSelector() as selector:
        try:
            while targets or pending:
                if check_cancel:
                    check_cancel()
                now = time.monotonic()
                if now >= deadline:
                    raise socket.timeout("timed out")
                if targets and (not pending or now >= next_try):
                    family, kind, proto, _, target = targets.popleft()
                    try:
                        sock = socket.socket(family, kind, proto)
                    except OSError as exc:
                        error = exc
                        continue
                    pending.add(sock)
                    try:
                        sock.setblocking(False)
                        status = sock.connect_ex(target)
                        if not status:
                            sock.settimeout(timeout)
                            pending.remove(sock)
                            return sock
                        if status not in _PENDING:
                            raise OSError(status, os.strerror(status))
                        selector.register(sock, selectors.EVENT_WRITE)
                        # Leave each remaining address a chance, even with a short deadline.
                        next_try = now + min(0.25, (deadline - now) / (len(targets) + 1))
                    except OSError as exc:
                        error = exc
                        pending.remove(sock)
                        sock.close()
                    continue
                wait = (min(deadline, next_try) if targets else deadline) - now
                for key, _ in selector.select(min(wait, 0.1) if check_cancel else wait):
                    sock = key.fileobj
                    selector.unregister(sock)
                    status = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                    if not status:
                        sock.settimeout(timeout)
                        pending.remove(sock)
                        return sock
                    error = OSError(status, os.strerror(status))
                    next_try = 0.0
                    pending.remove(sock)
                    sock.close()
            raise error
        finally:
            for sock in pending:
                sock.close()
