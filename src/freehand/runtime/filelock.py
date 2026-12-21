"""One lock on a file, held for as long as its holder works: a promise between Freehands, not a guard.

macOS and Linux lock a file with flock, which is released when the file is closed. Windows has no flock, so the
same promise is made with the byte-range lock that msvcrt offers, released the same way: when the file closes.
"""
from __future__ import annotations

import time
from typing import Any

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt
except ImportError:
    msvcrt = None  # type: ignore[assignment]

# How long a waiter keeps trying for a lock it cannot have yet. Long enough for a real turn to finish, short
# enough that a broken holder does not hang the person who waits.
WAIT_S = 120.0


class Busy(Exception):
    """Someone else holds the lock."""


def take(f: Any, blocking: bool = True) -> None:
    """Hold the lock on an open file. Raises Busy when it is held and *blocking* is False."""
    if fcntl is not None:
        flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
        try:
            fcntl.flock(f, flags)
        except OSError:
            raise Busy() from None
        return
    if msvcrt is None:
        return
    # msvcrt locks bytes counted from the file's current position, so the lock starts at the beginning and covers
    # one byte; the first byte of an empty file can be locked too, so the file needs no content.
    end = time.monotonic() + WAIT_S
    while True:
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return
        except OSError:
            if not blocking or time.monotonic() >= end:
                raise Busy() from None
            time.sleep(0.05)


def release(f: Any) -> None:
    """Let go of the lock on an open file."""
    if fcntl is not None:
        try:
            fcntl.flock(f, fcntl.LOCK_UN)
        except OSError:
            pass
        return
    if msvcrt is None:
        return
    try:
        f.flush()
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
