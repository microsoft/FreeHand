"""Local Windows transport for the persistent MCP proxy. Only JSON bytes cross the pipe."""
from __future__ import annotations

import _winapi as win
import ctypes as c
import hashlib
import math
import time
from ctypes import wintypes as w
from functools import lru_cache
from pathlib import Path


class _Security(c.Structure):
    _fields_ = [("length", w.DWORD), ("descriptor", w.LPVOID), ("inherit", w.BOOL)]


_kernel = c.WinDLL("kernel32", use_last_error=True)
_adv = c.WinDLL("advapi32", use_last_error=True)
_kernel.CreateNamedPipeW.restype = w.HANDLE
_kernel.CreateNamedPipeW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD,
                                     c.POINTER(_Security)]
_kernel.LocalFree.argtypes = [w.LPVOID]
_kernel.LocalFree.restype = w.LPVOID


def _check(ok: int) -> None:
    if not ok:
        raise c.WinError(c.get_last_error())


@lru_cache(maxsize=1)
def _user() -> str:
    # GetCurrentProcessToken() is a pseudo-handle. TOKEN_USER starts with a pointer to the account SID.
    token, size = w.HANDLE(-4), w.DWORD()
    _adv.GetTokenInformation(token, 1, None, 0, c.byref(size))
    data = c.create_string_buffer(size.value)
    _check(_adv.GetTokenInformation(token, 1, data, size, c.byref(size)))
    return _sid(w.LPVOID.from_buffer(data))


def _sid(pointer: w.LPVOID) -> str:
    text = w.LPWSTR()
    _check(_adv.ConvertSidToStringSidW(pointer, c.byref(text)))
    try:
        return text.value
    finally:
        _kernel.LocalFree(text)


def _name(path: Path) -> str:
    key = f"{_user()}:{path}".encode("utf-8")
    return r"\\.\pipe\freehand-mcp-" + hashlib.sha256(key).hexdigest()


def _create(name: str) -> int:
    # Set both owner and a protected access list. A default pipe can grant read access to other accounts.
    descriptor = w.LPVOID()
    sddl = f"O:{_user()}D:P(A;;GA;;;{_user()})"
    _check(_adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, c.byref(descriptor), None))
    try:
        security = _Security(c.sizeof(_Security), descriptor, False)
        handle = _kernel.CreateNamedPipeW(name, win.PIPE_ACCESS_DUPLEX | win.FILE_FLAG_OVERLAPPED,
                                          0x08, 255, 65536, 65536, 0, c.byref(security))  # reject remote clients
        if handle == w.HANDLE(-1).value:
            raise c.WinError(c.get_last_error())
        return handle
    finally:
        _kernel.LocalFree(descriptor)


def _verify_owner(handle: int) -> None:
    # A pipe name alone is not proof that this account started the server. Check before sending any arguments.
    owner, descriptor = w.LPVOID(), w.LPVOID()
    error = _adv.GetSecurityInfo(w.HANDLE(handle), 6, 1, c.byref(owner), None, None, None, c.byref(descriptor))
    if error:
        raise c.WinError(error)
    try:
        if not owner.value or _sid(owner) != _user():
            raise PermissionError("MCP pipe belongs to another account")
    finally:
        _kernel.LocalFree(descriptor)


def _finish(operation, timeout: float) -> int:
    try:
        if win.WaitForSingleObject(operation.event, min(math.ceil(timeout * 1000), 0xfffffffe)) == win.WAIT_TIMEOUT:
            raise TimeoutError
    except BaseException:
        operation.cancel()
        operation.GetOverlappedResult(True)
        raise
    size, error = operation.GetOverlappedResult(True)
    if error:
        raise c.WinError(error)
    return size


class Pipe:
    def __init__(self, handle: int, timeout: float) -> None:
        self.handle = handle
        self.timeout = timeout

    def close(self) -> None:
        win.CloseHandle(self.handle)

    def sendall(self, data: bytes) -> None:
        op, _ = win.WriteFile(self.handle, data, overlapped=True)
        if _finish(op, self.timeout) != len(data):
            raise OSError("incomplete MCP pipe write")

    def recv(self, size: int) -> bytes:
        op, _ = win.ReadFile(self.handle, size, overlapped=True)
        _finish(op, self.timeout)
        return op.getbuffer()


def connect(path: Path, timeout: float) -> Pipe:
    name = _name(path)
    deadline = time.monotonic() + timeout
    while True:
        try:
            # SECURITY_SQOS_PRESENT with anonymous impersonation level.
            handle = win.CreateFile(name, win.GENERIC_READ | win.GENERIC_WRITE, 0, 0, win.OPEN_EXISTING,
                                    win.FILE_FLAG_OVERLAPPED | 0x100000, 0)
            break
        except OSError as exc:
            if exc.winerror != win.ERROR_PIPE_BUSY:
                raise
            if time.monotonic() >= deadline:
                raise TimeoutError from None
            time.sleep(0.02)
    try:
        _verify_owner(handle)
        return Pipe(handle, timeout)
    except BaseException:
        win.CloseHandle(handle)
        raise


class Listener:
    def __init__(self, path: Path) -> None:
        self.name = _name(path)
        self.handle = _create(self.name)
        self.pending = None

    def accept(self, timeout: float) -> Pipe:
        # Keep the same pending connection across idle checks; never close a pipe under a waiting client.
        if self.pending is None:
            try:
                self.pending = win.ConnectNamedPipe(self.handle, overlapped=True)
            except OSError as exc:
                if exc.winerror != win.ERROR_NO_DATA:
                    raise
                # A queued ping may have expired before the previous tool completed.
                old, self.handle = self.handle, _create(self.name)
                win.CloseHandle(old)
                raise TimeoutError from None
        if win.WaitForSingleObject(self.pending.event, 1000) == win.WAIT_TIMEOUT:
            raise TimeoutError
        _, error = self.pending.GetOverlappedResult(True)
        self.pending = None
        if error:
            raise c.WinError(error)
        current, self.handle = self.handle, _create(self.name)
        return Pipe(current, timeout)

    def close(self) -> None:
        if self.handle is not None:
            try:
                if self.pending is not None:
                    self.pending.cancel()
                    self.pending.GetOverlappedResult(True)
            finally:
                win.CloseHandle(self.handle)
                self.handle = None
