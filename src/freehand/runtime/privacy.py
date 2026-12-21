"""Keep a path out of reach of everyone but the account that owns it.

macOS and Linux say this with mode bits: the owner keeps everything and the group and the rest get nothing. Windows
has no mode bits to tighten, so the same promise is made there with an access control list that names only the
owner, the system and the administrators, and with the parent's own rules switched off so that nothing widens it
later. Everything written here stays inside the standard library, and the Windows half only runs on Windows.
"""
from __future__ import annotations

import os
import re
import stat
from pathlib import Path

IS_WINDOWS = os.name == "nt"

# The two shapes of the promise: a file, and a directory that hands the same rule on to whatever is made inside it.
FILE_SDDL = "D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FA;;;OW)"
DIR_SDDL = "D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;OW)"

# The accounts a private path may name besides its owner: the system, and the administrators who could take it anyway.
WELL_KNOWN = {"SY", "BA"}


def seal_file(path: Path) -> None:
    """Make *path* reachable only by its owner."""
    if IS_WINDOWS:
        _seal(path, FILE_SDDL)
    else:
        os.chmod(path, 0o600)


def seal_dir(path: Path) -> None:
    """Make *path*, and whatever is made inside it, reachable only by its owner."""
    if IS_WINDOWS:
        _seal(path, DIR_SDDL)
    else:
        os.chmod(path, 0o700)


def owner_only(path: Path) -> bool:
    """Whether only the owner of *path* may reach it, the system and the administrators excepted."""
    if IS_WINDOWS:
        return _owner_only(path)
    try:
        return stat.S_IMODE(path.stat().st_mode) & 0o077 == 0
    except OSError:
        return False


def owned_by_us(path: Path) -> bool:
    """Whether this account owns *path*, and so may tighten it without locking another account out."""
    if IS_WINDOWS:
        return _owned_by_us(path)
    try:
        return path.stat().st_uid == os.getuid()
    except (OSError, AttributeError):
        return False


def tighten_dir(path: Path) -> bool:
    """Seal *path*: give it owner-only rules of its own, if this account owns it.

    A directory another account owns is left alone: tightening it would lock that account out of its own files."""
    if not owned_by_us(path) or _already_sealed(path):
        return False
    seal_dir(path)
    return True


def tighten_file(path: Path) -> bool:
    """Seal *path*, so that it stays private whatever happens to the directory around it."""
    if not owned_by_us(path) or _already_sealed(path):
        return False
    seal_file(path)
    return True


def _already_sealed(path: Path) -> bool:
    """Whether *path* already keeps owner-only rules of its own."""
    if IS_WINDOWS:
        return _sealed(path)
    try:
        return stat.S_IMODE(path.stat().st_mode) & 0o077 == 0
    except OSError:
        return False


if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    _SDDL_REVISION = 1
    _SE_FILE_OBJECT = 1
    _OWNER = 0x00000001
    _DACL = 0x00000004
    _PROTECTED_DACL = 0x80000000
    _TOKEN_QUERY = 0x0008
    _TOKEN_USER = 1
    _READ_CONTROL = 0x00020000
    _SYNCHRONIZE = 0x00100000
    _READ_ATTRIBUTES = 0x00000020
    # The right to look at a path's own permissions or its size says nothing about who may read what is in it.
    _NO_SHARING = _READ_CONTROL | _SYNCHRONIZE | _READ_ATTRIBUTES

    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p)]
    _advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wintypes.BOOL
    _advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
        ctypes.POINTER(ctypes.c_wchar_p), ctypes.POINTER(ctypes.c_ulong)]
    _advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
    _advapi32.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p)]
    _advapi32.GetSecurityDescriptorDacl.restype = wintypes.BOOL
    _advapi32.GetSecurityDescriptorDacl.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL), ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.BOOL)]
    _advapi32.SetNamedSecurityInfoW.restype = wintypes.DWORD
    _advapi32.SetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    _advapi32.OpenProcessToken.restype = wintypes.BOOL
    _advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    _advapi32.GetTokenInformation.restype = wintypes.BOOL
    _advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    _advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p

    class _SidAndAttributes(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]

    class _TokenUser(ctypes.Structure):
        _fields_ = [("User", _SidAndAttributes)]

    _MARKER = re.compile(r"([OGDS]):")
    _ACE = re.compile(r"\(([^()]*)\)")
    _RIGHTS = {
        "GA": 0x10000000, "GR": 0x80000000, "GW": 0x40000000, "GX": 0x20000000,
        "RC": 0x00020000, "SD": 0x00040000, "WD": 0x00080000, "DE": 0x00010000,
        "RP": 0x00000008, "WP": 0x00000010, "CO": 0x00000040, "CR": 0x00000100,
        "FA": 0x001F01FF, "FR": 0x00120089, "FW": 0x00120116, "FX": 0x001200A0,
    }

    _current_user_sid: str | None = None

    def _seal(path: Path, sddl: str) -> None:
        """Put *sddl* on *path* and stop it taking any of its parent's rules."""
        descriptor = ctypes.c_void_p()
        if not _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                sddl, _SDDL_REVISION, ctypes.byref(descriptor), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            present = wintypes.BOOL()
            dacl = ctypes.c_void_p()
            defaulted = wintypes.BOOL()
            if not _advapi32.GetSecurityDescriptorDacl(descriptor, ctypes.byref(present),
                                                      ctypes.byref(dacl), ctypes.byref(defaulted)):
                raise ctypes.WinError(ctypes.get_last_error())
            code = _advapi32.SetNamedSecurityInfoW(str(path), _SE_FILE_OBJECT, _DACL | _PROTECTED_DACL,
                                                    None, None, dacl, None)
            if code:
                raise ctypes.WinError(code)
        finally:
            _kernel32.LocalFree(descriptor)

    def _sections(sddl: str) -> dict[str, str]:
        """The parts of a security descriptor: the owner, the group, the access control list, the audit list."""
        parts: dict[str, str] = {}
        markers = list(_MARKER.finditer(sddl))
        for index, marker in enumerate(markers):
            end = markers[index + 1].start() if index + 1 < len(markers) else len(sddl)
            parts[marker.group(1)] = sddl[marker.end():end]
        return parts

    def _access(rights: str) -> int:
        """The access an access control entry hands out, as a mask."""
        mask = 0
        for token in rights.split(","):
            token = token.strip()
            if token.lower().startswith("0x"):
                mask |= int(token, 16)
            elif token in _RIGHTS:
                mask |= _RIGHTS[token]
            else:
                return -1                    # a name this code does not know is treated as access of its own
        return mask

    def _named(dacl: str) -> set[str]:
        """The accounts an access control list lets in."""
        names: set[str] = set()
        for ace in _ACE.finditer(dacl):
            fields = ace.group(1).split(";")
            if len(fields) < 6 or fields[0].upper() != "A":
                continue                    # a denying entry takes access away, it does not hand it out
            if _access(fields[2]) & ~_NO_SHARING == 0:
                continue                    # nothing but the right to look at the permissions themselves
            names.add(fields[5].strip())
        return names

    def _descriptor(path: Path) -> tuple[str, str | None, str]:
        """The owner of *path*, the access control list that guards it, and that list's own flags."""
        descriptor = ctypes.c_void_p()
        code = _advapi32.GetNamedSecurityInfoW(str(path), _SE_FILE_OBJECT, _OWNER | _DACL,
                                                None, None, None, None, ctypes.byref(descriptor))
        if code:
            raise ctypes.WinError(code)
        try:
            text = ctypes.c_wchar_p()
            size = ctypes.c_ulong(0)
            if not _advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                    descriptor, _SDDL_REVISION, _OWNER | _DACL, ctypes.byref(text), ctypes.byref(size)):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                sddl = text.value or ""
            finally:
                _kernel32.LocalFree(ctypes.cast(text, ctypes.c_void_p))
        finally:
            _kernel32.LocalFree(descriptor)
        parts = _sections(sddl)
        dacl = parts.get("D")
        flags = dacl.split("(")[0] if dacl else ""
        return parts.get("O", ""), dacl, flags

    def _only_owner(dacl: str | None, owner: str) -> bool:
        """Whether an access control list lets in nobody but the owner, the system and the administrators."""
        if dacl is None:
            return False                # no access control list at all means everyone may reach it
        allowed = set(WELL_KNOWN)
        if owner:
            allowed.add(owner)
        named = {owner if name == "OW" else name for name in _named(dacl)}
        return named <= allowed

    def _owner_only(path: Path) -> bool:
        """Whether only the owner of *path* may reach it."""
        try:
            owner, dacl, _ = _descriptor(path)
        except OSError:
            return False
        return _only_owner(dacl, owner)

    def _sealed(path: Path) -> bool:
        """Whether *path* keeps owner-only rules of its own, rather than taking them from the directory around it."""
        try:
            owner, dacl, flags = _descriptor(path)
        except OSError:
            return False
        return "P" in flags and _only_owner(dacl, owner)

    def _sid(pointer: ctypes.c_void_p) -> str:
        """An identifier the way Windows writes it: S-1-5-21-..."""
        text = ctypes.c_wchar_p()
        if not _advapi32.ConvertSidToStringSidW(pointer, ctypes.byref(text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return text.value or ""
        finally:
            _kernel32.LocalFree(ctypes.cast(text, ctypes.c_void_p))

    def _current_user() -> str:
        """This account's own identifier, the way Windows writes it."""
        global _current_user_sid
        if _current_user_sid is None:
            token = wintypes.HANDLE()
            if not _advapi32.OpenProcessToken(_kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                buffer = ctypes.create_string_buffer(1024)
                size = ctypes.c_ulong(0)
                if not _advapi32.GetTokenInformation(token, _TOKEN_USER, buffer, 1024, ctypes.byref(size)):
                    raise ctypes.WinError(ctypes.get_last_error())
                user = ctypes.cast(buffer, ctypes.POINTER(_TokenUser)).contents.User
                _current_user_sid = _sid(user.Sid)
            finally:
                _kernel32.CloseHandle(token)
        return _current_user_sid

    def _owned_by_us(path: Path) -> bool:
        """Whether this account owns *path*."""
        try:
            owner, _, _ = _descriptor(path)
        except OSError:
            return False
        return bool(owner) and owner == _current_user()
