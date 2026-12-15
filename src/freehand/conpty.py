"""Windows pseudo-console (ConPTY) for the integrated terminals, with the standard library only.

Windows has no forkpty, so an interactive shell is started inside a pseudo-console: the ConPTY translates the
console's own events into a pipe the program reads, and the pipe's bytes into console input. The interface is the
one freehand.terminals.Terminal offers on macOS and Linux, so the workbench does not care which one it got.

Only Windows has this module; importing it anywhere else fails on purpose.
"""
from __future__ import annotations

import codecs
import os
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import ctypes
from ctypes import wintypes

if os.name != "nt":  # pragma: no cover - the module is imported only where it can work
    raise ImportError("the Windows pseudo-console is only available on Windows")

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# --- Windows constants ---------------------------------------------------------------

PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016      # the attribute that binds a process to a pseudo-console
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
STARTF_USESTDHANDLES = 0x00000100
CREATE_UNICODE_ENVIRONMENT = 0x00000400
CREATE_NEW_CONSOLE = 0x00000010
HANDLE_FLAG_INHERIT = 0x00000001
PIPE_NOWAIT = 0x00000001
ERROR_NO_DATA = 232
ERROR_PIPE_BUSY = 231
ERROR_BROKEN_PIPE = 109
ERROR_OPERATION_ABORTED = 995
WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
INFINITE = 0xFFFFFFFF


class COORD(ctypes.Structure):
    _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", wintypes.LPVOID),
                ("bInheritHandle", wintypes.BOOL)]


class STARTUPINFO(ctypes.Structure):
    """The part of the process start-up information that ctypes.wintypes does not carry itself."""
    _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCharCount", wintypes.DWORD),
                ("dwYCharCount", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", wintypes.LPBYTE),
                ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]


class STARTUPINFOEX(ctypes.Structure):
    _fields_ = [("StartupInfo", STARTUPINFO), ("lpAttributeList", wintypes.LPVOID)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE), ("dwProcessId", wintypes.DWORD),
                ("dwThreadId", wintypes.DWORD)]


CreatePseudoConsole = kernel32.CreatePseudoConsole
CreatePseudoConsole.argtypes = [COORD, wintypes.HANDLE, wintypes.HANDLE, wintypes.DWORD,
                                ctypes.POINTER(wintypes.HANDLE)]
CreatePseudoConsole.restype = ctypes.c_long

ResizePseudoConsole = kernel32.ResizePseudoConsole
ResizePseudoConsole.argtypes = [wintypes.HANDLE, COORD]
ResizePseudoConsole.restype = ctypes.c_long

ClosePseudoConsole = kernel32.ClosePseudoConsole
ClosePseudoConsole.argtypes = [wintypes.HANDLE]
ClosePseudoConsole.restype = None

InitializeProcThreadAttributeList = kernel32.InitializeProcThreadAttributeList
InitializeProcThreadAttributeList.argtypes = [wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                                              ctypes.POINTER(ctypes.c_size_t)]
InitializeProcThreadAttributeList.restype = wintypes.BOOL

UpdateProcThreadAttribute = kernel32.UpdateProcThreadAttribute
UpdateProcThreadAttribute.argtypes = [wintypes.LPVOID, wintypes.DWORD, ctypes.c_size_t, wintypes.LPVOID,
                                      ctypes.c_size_t, wintypes.LPVOID, wintypes.LPVOID]
UpdateProcThreadAttribute.restype = wintypes.BOOL

DeleteProcThreadAttributeList = kernel32.DeleteProcThreadAttributeList
DeleteProcThreadAttributeList.argtypes = [wintypes.LPVOID]
DeleteProcThreadAttributeList.restype = None

CreatePipe = kernel32.CreatePipe
CreatePipe.argtypes = [ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE),
                       ctypes.POINTER(SECURITY_ATTRIBUTES), wintypes.DWORD]
CreatePipe.restype = wintypes.BOOL

SetHandleInformation = kernel32.SetHandleInformation
SetHandleInformation.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]
SetHandleInformation.restype = wintypes.BOOL

SetNamedPipeHandleState = kernel32.SetNamedPipeHandleState
SetNamedPipeHandleState.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID, wintypes.LPVOID]
SetNamedPipeHandleState.restype = wintypes.BOOL

CreateProcessW = kernel32.CreateProcessW
CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.POINTER(SECURITY_ATTRIBUTES),
                           ctypes.POINTER(SECURITY_ATTRIBUTES), wintypes.BOOL, wintypes.DWORD, wintypes.LPVOID,
                           wintypes.LPCWSTR, ctypes.POINTER(STARTUPINFOEX),
                           ctypes.POINTER(PROCESS_INFORMATION)]
CreateProcessW.restype = wintypes.BOOL

ReadFile = kernel32.ReadFile
ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                     wintypes.LPVOID]
ReadFile.restype = wintypes.BOOL

WriteFile = kernel32.WriteFile
WriteFile.argtypes = [wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                      wintypes.LPVOID]
WriteFile.restype = wintypes.BOOL

GetExitCodeProcess = kernel32.GetExitCodeProcess
GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
GetExitCodeProcess.restype = wintypes.BOOL

TerminateProcess = kernel32.TerminateProcess
TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
TerminateProcess.restype = wintypes.BOOL

WaitForSingleObject = kernel32.WaitForSingleObject
WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
WaitForSingleObject.restype = wintypes.DWORD

CloseHandle = kernel32.CloseHandle
CloseHandle.argtypes = [wintypes.HANDLE]
CloseHandle.restype = wintypes.BOOL


def _failed(hr: int) -> None:
    if hr < 0:
        raise OSError(f"The Windows pseudo-console failed (0x{hr & 0xFFFFFFFF:08X}). "
                      "It needs Windows 10 version 1809 or newer.")


def _shell() -> str:
    """The shell a terminal starts: PowerShell when it is installed, the command processor otherwise."""
    for name in ("pwsh.exe", "powershell.exe"):
        found = shutil.which(name)
        if found:
            return found
    return os.environ.get("COMSPEC") or "cmd.exe"


class _Process:
    """The handle of the shell inside the pseudo-console, shaped like the process object the workbench expects."""

    def __init__(self, console: "ConPTY") -> None:
        self._console = console

    def poll(self) -> int | None:
        return self._console.poll()

    def wait(self, timeout: float | None = None) -> int | None:
        return self._console.wait(timeout)


class ConPTY:
    def __init__(self, cwd: Path, owner: str) -> None:
        self.id, self.owner, self.cwd, self.name = uuid.uuid4().hex, owner, str(cwd), ""
        self.lock = threading.Lock()
        self.output, self.offset = "", 0
        self.started = time.time()
        self.hcon = wintypes.HANDLE()
        self.pid = 0
        self.process = _Process(self)
        self._handle = wintypes.HANDLE()
        self._stdin = wintypes.HANDLE()
        self._stdout = wintypes.HANDLE()
        self._closed = False
        try:
            self._pipes()
            self._pseudoconsole()
            self._spawn(cwd)
        except BaseException:
            self._cleanup()
            raise
        threading.Thread(target=self._read, daemon=True, name="freehand-conpty").start()

    # ---- setup ------------------------------------------------------------------------ #

    def _pipes(self) -> None:
        """Two pipes: the console reads the one the person writes into, and writes the one the person reads."""
        sa = SECURITY_ATTRIBUTES()
        sa.nLength = ctypes.sizeof(SECURITY_ATTRIBUTES)
        sa.bInheritHandle = False
        console_in_read, console_in_write = wintypes.HANDLE(), wintypes.HANDLE()
        if not CreatePipe(ctypes.byref(console_in_read), ctypes.byref(console_in_write), ctypes.byref(sa), 0):
            raise OSError("The Windows pseudo-console could not make its input pipe.")
        console_out_read, console_out_write = wintypes.HANDLE(), wintypes.HANDLE()
        if not CreatePipe(ctypes.byref(console_out_read), ctypes.byref(console_out_write), ctypes.byref(sa), 0):
            CloseHandle(console_in_read)
            CloseHandle(console_in_write)
            raise OSError("The Windows pseudo-console could not make its output pipe.")
        # None of the ends may be inherited: the shell does not need them (the console gives it its own streams),
        # and a shell that holds the console's ends open would keep the terminal alive after it ends.
        SetHandleInformation(console_in_write, HANDLE_FLAG_INHERIT, 0)
        SetHandleInformation(console_out_read, HANDLE_FLAG_INHERIT, 0)
        SetHandleInformation(console_in_read, HANDLE_FLAG_INHERIT, 0)
        SetHandleInformation(console_out_write, HANDLE_FLAG_INHERIT, 0)
        self._console_in_read, self._console_in_write = console_in_read, console_in_write
        self._console_out_read, self._console_out_write = console_out_read, console_out_write
        self._stdin, self._stdout = console_in_write, console_out_read

    def _pseudoconsole(self) -> None:
        size = COORD(100, 30)
        _failed(CreatePseudoConsole(size, self._console_in_read, self._console_out_write, 0,
                                    ctypes.byref(self.hcon)))
        # The console has its own ends of the pipes now. Ours would keep the output pipe open for good: the reader
        # would wait for an end of file that never comes, and the handles would pile up with every terminal.
        CloseHandle(self._console_in_read)
        CloseHandle(self._console_out_write)
        self._console_in_read, self._console_out_write = wintypes.HANDLE(), wintypes.HANDLE()

    def _spawn(self, cwd: Path) -> None:
        size = ctypes.c_size_t()
        # The first call only asks how much room the list needs, so it fails on purpose, with a buffer that is too
        # small: what matters is the size it reports.
        InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        if not size.value:
            raise OSError("The Windows pseudo-console could not prepare the process attributes.")
        attributes = ctypes.create_string_buffer(size.value)
        if not InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(size)):
            raise OSError("The Windows pseudo-console could not prepare the process attributes.")
        try:
            # The attribute carries the console's handle as its value, not a pointer to it.
            if not UpdateProcThreadAttribute(attributes, 0, PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
                                             self.hcon, ctypes.sizeof(wintypes.HANDLE), None, None):
                raise OSError("The Windows pseudo-console could not attach the process to it.")
            env = {**os.environ, "TERM": "xterm-256color", "COLORTERM": "truecolor"}
            # A Unicode environment block is a run of "name=value" pairs, each ended by a null, the whole ended by two.
            block = "".join(f"{key}={value}\0" for key, value in env.items()).encode("utf-16-le") + b"\0\0"
            shell = _shell()
            info = STARTUPINFOEX()
            info.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEX)
            # The shell has to talk to the pseudo-console itself and to nothing else. Windows wires a process to the
            # console of the pseudo-console it is attached to only when its own standard handles are empty and it says
            # that it uses them: left alone, the shell would inherit the streams of this process, write its prompt
            # past the terminal, and read an end of file that ends it right away.
            info.StartupInfo.dwFlags = STARTF_USESTDHANDLES
            info.StartupInfo.hStdInput = None
            info.StartupInfo.hStdOutput = None
            info.StartupInfo.hStdError = None
            info.lpAttributeList = ctypes.cast(attributes, wintypes.LPVOID)
            process = PROCESS_INFORMATION()
            if not CreateProcessW(None, ctypes.create_unicode_buffer(f'"{shell}"'), None, None, False,
                                  EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT, block, str(cwd),
                                  ctypes.byref(info), ctypes.byref(process)):
                raise OSError(f"The shell could not be started (error {ctypes.get_last_error()}).")
            self._handle = process.hProcess
            self.pid = process.dwProcessId
            # CreateProcessW returns an open primary-thread handle that ConPTY never uses; close it to avoid leaks.
            if process.hThread:
                CloseHandle(process.hThread)
        finally:
            DeleteProcThreadAttributeList(attributes)

    # ---- reading and writing ---------------------------------------------------------- #

    def _read(self) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        buffer = ctypes.create_string_buffer(16384)
        try:
            while True:
                read = wintypes.DWORD()
                if not ReadFile(self._stdout, buffer, len(buffer), ctypes.byref(read), None):
                    break
                if not read.value:
                    break
                with self.lock:
                    self.output += decoder.decode(buffer.raw[:read.value])
                    cut = max(0, len(self.output) - 1_000_000)
                    self.output = self.output[cut:]
                    self.offset += cut
        except OSError:
            pass
        finally:
            self.wait()

    def read(self, after: int = 0) -> dict[str, Any]:
        with self.lock:
            return {"id": self.id, "cwd": self.cwd, "owner": self.owner, "started": self.started, "name": self.name,
                    "output": self.output[max(0, after - self.offset):], "reset": after < self.offset,
                    "cursor": self.offset + len(self.output), "exit": self.poll()}

    def write(self, text: str) -> None:
        if self.poll() is not None:
            raise ValueError("This terminal has exited. Start a new terminal.")
        # A console reads a line break as a carriage return, the way a keyboard sends it. Text that arrives with
        # only a line feed - pasted from a Unix shell, or sent by a program - would leave the shell waiting for
        # more of the line, so every line break is turned into the carriage return that ends a line.
        data = text.replace("\r\n", "\r").replace("\n", "\r").encode()
        if len(data) > 65536:
            raise ValueError("Terminal input is limited to 64 KB.")
        deadline = time.monotonic() + 2
        while data:
            if time.monotonic() >= deadline:
                raise ValueError("Terminal input is blocked; only part of the paste may have been accepted.")
            written = wintypes.DWORD()
            if WriteFile(self._stdin, data, len(data), ctypes.byref(written), None):
                # A console takes what it has room for and the rest waits, so the rest is written again.
                if written.value >= len(data):
                    return
                data = data[written.value:]
                continue
            code = ctypes.get_last_error()
            if code not in (ERROR_NO_DATA, ERROR_PIPE_BUSY, ERROR_BROKEN_PIPE, ERROR_OPERATION_ABORTED):
                raise ValueError("This terminal has closed.")
            if code == ERROR_BROKEN_PIPE:
                raise ValueError("This terminal has closed.")
            time.sleep(0.02)

    def resize(self, rows: int, cols: int) -> None:
        if self.poll() is None:
            _failed(ResizePseudoConsole(self.hcon, COORD(max(10, min(cols, 500)), max(2, min(rows, 200)))))

    # ---- ending ----------------------------------------------------------------------- #

    def poll(self) -> int | None:
        if not self._handle:
            return None
        if WaitForSingleObject(self._handle, 0) == WAIT_TIMEOUT:
            return None
        code = wintypes.DWORD()
        GetExitCodeProcess(self._handle, ctypes.byref(code))
        return code.value

    def wait(self, timeout: float | None = None) -> int | None:
        if not self._handle:
            return None
        WaitForSingleObject(self._handle, INFINITE if timeout is None else int(timeout * 1000))
        code = wintypes.DWORD()
        GetExitCodeProcess(self._handle, ctypes.byref(code))
        return code.value

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._handle and self.poll() is None:
            # The shell may have children of its own, so the whole tree goes with it.
            subprocess.run(["taskkill", "/PID", str(self.pid), "/T", "/F"], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
                           check=False)
            self.wait(timeout=5)
        self._cleanup()

    def _cleanup(self) -> None:
        if self.hcon:
            ClosePseudoConsole(self.hcon)          # closes the console's own ends of the pipes
            self.hcon = wintypes.HANDLE()
        for handle in (self._handle, self._stdin, self._stdout, self._console_in_read, self._console_out_write):
            if handle:
                CloseHandle(handle)
        self._handle, self._stdin, self._stdout = wintypes.HANDLE(), wintypes.HANDLE(), wintypes.HANDLE()
        self._console_in_read, self._console_out_write = wintypes.HANDLE(), wintypes.HANDLE()
        # The console's own ends of the pipes belong to the console now: closing them here as well would close a
        # handle twice, which Windows does not forgive.
