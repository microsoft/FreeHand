"""A Windows pseudo console (ConPTY) for the integrated terminal, through ctypes and nothing else.

The console host gives the child a real console (so cmd.exe, PowerShell and full-screen programs behave) and turns
its screen into VT sequences on a pipe, which is what the browser terminal already draws. Importing this module on
POSIX is harmless; constructing `PseudoConsole` there raises.
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import threading
from pathlib import Path
from typing import Any

PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_UNICODE_ENVIRONMENT = 0x00000400
HANDLE_FLAG_INHERIT = 0x00000001
STILL_ACTIVE = 259
WAIT_TIMEOUT = 258
INFINITE = 0xFFFFFFFF
ERROR_BROKEN_PIPE = 109
ERROR_INVALID_HANDLE = 6


class _COORD(ctypes.Structure):
    _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32), ("lpReserved", ctypes.c_wchar_p), ("lpDesktop", ctypes.c_wchar_p),
        ("lpTitle", ctypes.c_wchar_p), ("dwX", ctypes.c_uint32), ("dwY", ctypes.c_uint32),
        ("dwXSize", ctypes.c_uint32), ("dwYSize", ctypes.c_uint32), ("dwXCountChars", ctypes.c_uint32),
        ("dwYCountChars", ctypes.c_uint32), ("dwFillAttribute", ctypes.c_uint32), ("dwFlags", ctypes.c_uint32),
        ("wShowWindow", ctypes.c_uint16), ("cbReserved2", ctypes.c_uint16), ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", ctypes.c_void_p), ("hStdOutput", ctypes.c_void_p), ("hStdError", ctypes.c_void_p)]


class _STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", _STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", ctypes.c_void_p), ("hThread", ctypes.c_void_p),
                ("dwProcessId", ctypes.c_uint32), ("dwThreadId", ctypes.c_uint32)]


class _SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", ctypes.c_uint32), ("lpSecurityDescriptor", ctypes.c_void_p),
                ("bInheritHandle", ctypes.c_int)]


_kernel32: Any = None
if os.name == "nt":
    try:
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _kernel32.CreatePipe.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
                                         ctypes.POINTER(_SECURITY_ATTRIBUTES), ctypes.c_uint32]
        _kernel32.CreatePipe.restype = ctypes.c_int
        _kernel32.SetHandleInformation.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32]
        _kernel32.SetHandleInformation.restype = ctypes.c_int
        _kernel32.CreatePseudoConsole.argtypes = [_COORD, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                                                  ctypes.POINTER(ctypes.c_void_p)]
        _kernel32.CreatePseudoConsole.restype = ctypes.c_long
        _kernel32.ResizePseudoConsole.argtypes = [ctypes.c_void_p, _COORD]
        _kernel32.ResizePseudoConsole.restype = ctypes.c_long
        _kernel32.ClosePseudoConsole.argtypes = [ctypes.c_void_p]
        _kernel32.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                                                ctypes.POINTER(ctypes.c_size_t)]
        _kernel32.InitializeProcThreadAttributeList.restype = ctypes.c_int
        _kernel32.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_size_t,
                                                        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p,
                                                        ctypes.c_void_p]
        _kernel32.UpdateProcThreadAttribute.restype = ctypes.c_int
        _kernel32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
        _kernel32.CreateProcessW.argtypes = [ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                             ctypes.c_int, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_wchar_p,
                                             ctypes.c_void_p, ctypes.POINTER(_PROCESS_INFORMATION)]
        _kernel32.CreateProcessW.restype = ctypes.c_int
        _kernel32.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                                       ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        _kernel32.ReadFile.restype = ctypes.c_int
        _kernel32.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                                        ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        _kernel32.WriteFile.restype = ctypes.c_int
        _kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        _kernel32.CloseHandle.restype = ctypes.c_int
        _kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        _kernel32.TerminateProcess.restype = ctypes.c_int
        _kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        _kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        _kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        _kernel32.GetExitCodeProcess.restype = ctypes.c_int
    except (AttributeError, OSError):        # pre-1809 Windows: say so when a terminal is asked for
        _kernel32 = None


def available() -> bool:
    """Whether this machine can host a pseudo console."""
    return _kernel32 is not None


def _last_error() -> int:
    return ctypes.get_last_error()


class PseudoConsole:
    """One ConPTY and the shell attached to it. `.poll`, `.wait` and `.pid` mirror `subprocess.Popen`."""

    def __init__(self, cwd: Path | str, shell: str | None = None, rows: int = 30, cols: int = 100) -> None:
        if _kernel32 is None:
            raise OSError("A pseudo console needs Windows 10 1809 or newer.")
        self.pid = 0
        self._lock = threading.Lock()
        self._closed = False
        self._hpc: Any = None
        self._input: Any = None
        self._output: Any = None
        self._process: Any = None
        self._start(str(cwd), shell or os.environ.get("COMSPEC") or "cmd.exe", rows, cols)

    # ---- start --------------------------------------------------------------------------------------------------- #
    def _start(self, cwd: str, shell: str, rows: int, cols: int) -> None:
        in_read = ctypes.c_void_p()
        in_write = ctypes.c_void_p()
        out_read = ctypes.c_void_p()
        out_write = ctypes.c_void_p()
        if not _kernel32.CreatePipe(ctypes.byref(in_read), ctypes.byref(in_write), None, 0):
            raise OSError(_last_error(), "CreatePipe")
        if not _kernel32.CreatePipe(ctypes.byref(out_read), ctypes.byref(out_write), None, 0):
            _kernel32.CloseHandle(in_read)
            _kernel32.CloseHandle(in_write)
            raise OSError(_last_error(), "CreatePipe")
        hpc = ctypes.c_void_p()
        status = _kernel32.CreatePseudoConsole(_COORD(max(10, min(cols, 500)), max(2, min(rows, 200))),
                                               in_read, out_write, 0, ctypes.byref(hpc))
        if status != 0 or not hpc.value:
            for handle in (in_read, in_write, out_read, out_write):
                _kernel32.CloseHandle(handle)
            raise OSError(f"CreatePseudoConsole failed (HRESULT {status & 0xFFFFFFFF:#x})")
        self._hpc, self._input, self._output = hpc, in_write, out_read
        attributes = self._attribute_list(hpc)
        startup = _STARTUPINFOEXW()
        startup.StartupInfo.cb = ctypes.sizeof(_STARTUPINFOEXW)
        # STARTF_USESTDHANDLES with NULL handles: without it CreateProcessW copies our pipe handles into the
        # child, which are invalid there, and the console never wires stdin/stdout to the pseudoconsole.
        startup.StartupInfo.dwFlags = 0x00000100
        startup.lpAttributeList = ctypes.cast(attributes, ctypes.c_void_p)
        info = _PROCESS_INFORMATION()
        command = ctypes.create_unicode_buffer(f'"{shell}"')
        try:
            ok = _kernel32.CreateProcessW(None, ctypes.cast(command, ctypes.c_void_p), None, None, False,
                                          EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT,
                                          None, cwd, ctypes.byref(startup), ctypes.byref(info))
        finally:
            if attributes:
                _kernel32.DeleteProcThreadAttributeList(attributes)
            _kernel32.CloseHandle(in_read)          # the conhost side, kept open until the child exists
            _kernel32.CloseHandle(out_write)
        if not ok:
            self.close()
            raise OSError(_last_error(), "CreateProcessW")
        _kernel32.CloseHandle(info.hThread)
        self.pid = int(info.dwProcessId)
        self._process = info.hProcess

    @staticmethod
    def _attribute_list(hpc: Any) -> Any:
        size = ctypes.c_size_t()
        _kernel32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(max(1, size.value))
        if not _kernel32.InitializeProcThreadAttributeList(buffer, 1, 0, ctypes.byref(size)):
            raise OSError(_last_error(), "InitializeProcThreadAttributeList")
        # The attribute's value is the HPCON itself, not the address of the variable holding it.
        ok = _kernel32.UpdateProcThreadAttribute(buffer, 0, PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
                                                 ctypes.c_void_p(hpc.value), ctypes.sizeof(ctypes.c_void_p),
                                                 None, None)
        if not ok:
            _kernel32.DeleteProcThreadAttributeList(buffer)
            raise OSError(_last_error(), "UpdateProcThreadAttribute")
        return buffer

    # ---- the stream ---------------------------------------------------------------------------------------------- #
    def read(self, size: int = 65536) -> bytes:
        data = ctypes.create_string_buffer(size)
        read = ctypes.c_uint32()
        if not _kernel32.ReadFile(self._output, data, size, ctypes.byref(read), None):
            error = _last_error()
            if error in (ERROR_BROKEN_PIPE, ERROR_INVALID_HANDLE):
                return b""
            raise OSError(error, "ReadFile")
        return data.raw[:read.value]

    def write(self, data: bytes) -> int:
        written = ctypes.c_uint32()
        buffer = ctypes.create_string_buffer(data, max(1, len(data)))
        if not _kernel32.WriteFile(self._input, ctypes.cast(buffer, ctypes.c_void_p), len(data),
                                   ctypes.byref(written), None):
            raise OSError(_last_error(), "WriteFile")
        return int(written.value)

    def resize(self, rows: int, cols: int) -> None:
        hpc = self._hpc
        if hpc is not None:
            _kernel32.ResizePseudoConsole(hpc, _COORD(max(10, min(cols, 500)), max(2, min(rows, 200))))

    # ---- process ------------------------------------------------------------------------------------------------- #
    def poll(self) -> int | None:
        if self._process is None:
            return 0 if self._closed else None
        code = ctypes.c_uint32()
        if not _kernel32.GetExitCodeProcess(self._process, ctypes.byref(code)):
            return None
        return None if code.value == STILL_ACTIVE else int(code.value)

    def wait(self, timeout: float | None = None) -> int:
        if self._process is None:
            return 0
        milliseconds = INFINITE if timeout is None else max(0, int(timeout * 1000))
        result = _kernel32.WaitForSingleObject(self._process, milliseconds)
        if result == WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired("conpty", timeout)
        code = self.poll()
        return 0 if code is None else code

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            hpc, self._hpc = self._hpc, None
        if hpc is not None:
            _kernel32.ClosePseudoConsole(hpc)
        if self._process is not None:
            try:
                self.wait(2)
            except subprocess.TimeoutExpired:
                _kernel32.TerminateProcess(self._process, 1)
                try:
                    self.wait(5)
                except subprocess.TimeoutExpired:
                    pass
            _kernel32.CloseHandle(self._process)
            self._process = None
        for handle in (self._input, self._output):
            if handle is not None:
                _kernel32.CloseHandle(handle)
        self._input = self._output = None

    def __del__(self) -> None:                       # a terminal dropped without close() must not leave a shell
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass
