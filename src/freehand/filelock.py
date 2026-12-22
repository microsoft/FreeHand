"""A small cross-process file lock: POSIX uses fcntl, Windows uses msvcrt.

The Windows lock is placed on one byte at the start of the file. It is exclusive (there is no shared/read lock),
so a probe that only needs to know whether someone else holds it takes the lock briefly and releases it at once.
"""
from __future__ import annotations

import os
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt
except ImportError:  # pragma: no cover
    msvcrt = None  # type: ignore[assignment]


def _ensure_byte(f: Any) -> None:
    """msvcrt.locking locks a byte range; the file must contain it."""
    try:
        end = f.seek(0, os.SEEK_END)
        if end == 0:
            mode = getattr(f, "mode", "")
            if "b" in mode:
                f.write(b"\x00")
            else:
                buf = getattr(f, "buffer", None)
                if buf is not None:
                    buf.write(b"\x00")
                    buf.flush()
                else:
                    f.write("\x00")
            f.flush()
    except OSError:
        pass
    try:
        f.seek(0)
    except OSError:
        pass


def try_lock(f: Any) -> bool:
    """Take an exclusive non-blocking lock on *f*. Returns False when another process holds it."""
    if fcntl is not None:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True
    if msvcrt is not None:
        _ensure_byte(f)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    return True


def lock(f: Any) -> None:
    """Take an exclusive blocking lock on *f*."""
    if fcntl is not None:
        fcntl.flock(f, fcntl.LOCK_EX)
        return
    if msvcrt is not None:
        import time
        while True:
            if try_lock(f):
                return
            time.sleep(0.05)


def unlock(f: Any) -> None:
    """Release a lock taken by try_lock/lock."""
    if fcntl is not None:
        try:
            fcntl.flock(f, fcntl.LOCK_UN)
        except OSError:
            pass
        return
    if msvcrt is not None:
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
