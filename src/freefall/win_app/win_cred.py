"""Windows Credential Manager storage for API keys (ctypes, no dependencies).

Keys are stored per environment variable name under target ``freefall/<VAR>``
so they never touch config files or logs, matching the macOS Keychain model.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
ERROR_NOT_FOUND = 1168
TARGET_PREFIX = "freefall/"


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class _CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", _FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


_PCREDENTIALW = ctypes.POINTER(_CREDENTIALW)


def _advapi32():
    dll = ctypes.WinDLL("advapi32", use_last_error=True)
    dll.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_PCREDENTIALW)]
    dll.CredReadW.restype = wintypes.BOOL
    dll.CredWriteW.argtypes = [_PCREDENTIALW, wintypes.DWORD]
    dll.CredWriteW.restype = wintypes.BOOL
    dll.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    dll.CredDeleteW.restype = wintypes.BOOL
    dll.CredFree.argtypes = [ctypes.c_void_p]
    dll.CredFree.restype = None
    return dll


def _target(env_name: str) -> str:
    return f"{TARGET_PREFIX}{env_name}"


def read_key(env_name: str) -> str | None:
    """Return the saved secret for ``env_name``, or None if absent."""
    if sys.platform != "win32" or not env_name:
        return None
    dll = _advapi32()
    cred_ptr = _PCREDENTIALW()
    if not dll.CredReadW(_target(env_name), CRED_TYPE_GENERIC, 0, ctypes.byref(cred_ptr)):
        err = ctypes.get_last_error()
        if err == ERROR_NOT_FOUND:
            return None
        return None
    try:
        cred = cred_ptr.contents
        size = int(cred.CredentialBlobSize)
        if size <= 0 or not cred.CredentialBlob:
            return None
        raw = bytes(cred.CredentialBlob[:size])
        return raw.decode("utf-16-le")
    finally:
        dll.CredFree(cred_ptr)


def has_key(env_name: str) -> bool:
    """True when a credential exists for ``env_name``."""
    return bool(read_key(env_name))


def write_key(env_name: str, secret: str) -> bool:
    """Save ``secret`` in Windows Credential Manager for ``env_name``."""
    if sys.platform != "win32" or not env_name:
        return False
    secret = secret.strip()
    if not secret:
        return delete_key(env_name)
    dll = _advapi32()
    blob = secret.encode("utf-16-le")
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    cred = _CREDENTIALW()
    cred.Flags = 0
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = _target(env_name)
    cred.Comment = "Freefall model API key"
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = buf
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE
    cred.UserName = env_name
    return bool(dll.CredWriteW(ctypes.byref(cred), 0))


def delete_key(env_name: str) -> bool:
    """Remove any saved credential for ``env_name``."""
    if sys.platform != "win32" or not env_name:
        return False
    dll = _advapi32()
    ok = dll.CredDeleteW(_target(env_name), CRED_TYPE_GENERIC, 0)
    if not ok and ctypes.get_last_error() == ERROR_NOT_FOUND:
        return True
    return bool(ok)
