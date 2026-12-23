"""API keys kept in Windows Credential Manager (the user's own vault,
encrypted with their sign-in), as the Mac app keeps them in the login
Keychain. Only `freefall start` reads and writes them, and only when the user
said yes; a key set in the environment always wins. Config files never hold
a key (config.py).

One generic credential per environment variable: `Freefall/OPENAI_API_KEY`.
It shows in Control Panel > Credential Manager > Windows Credentials, where
the user can delete it. No keys are stored on other systems.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

PREFIX = "Freefall/"
ERROR_NOT_FOUND = 1168
_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2  # this user on this computer, not roamed
MAX_KEY_BYTES = 2560  # CRED_MAX_CREDENTIAL_BLOB_SIZE


class CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


def available() -> bool:
    return sys.platform == "win32"


def _advapi32():  # pragma: no cover - Windows only (tests/test_keystore.py runs it there)
    dll = ctypes.WinDLL("advapi32", use_last_error=True)
    dword, name = wintypes.DWORD, wintypes.LPCWSTR
    pointer = ctypes.POINTER(CREDENTIALW)
    for fn, res, args in (
        (dll.CredWriteW, wintypes.BOOL, [pointer, dword]),
        (dll.CredReadW, wintypes.BOOL, [name, dword, dword, ctypes.POINTER(pointer)]),
        (dll.CredDeleteW, wintypes.BOOL, [name, dword, dword]),
        (dll.CredFree, None, [ctypes.c_void_p]),
    ):
        fn.restype, fn.argtypes = res, args
    return dll


def read(env_name: str) -> str | None:  # pragma: no cover - Windows only
    """The saved key, or None when there is none (or no store)."""
    if not available():
        return None
    dll = _advapi32()
    found = ctypes.POINTER(CREDENTIALW)()
    if not dll.CredReadW(PREFIX + env_name, _CRED_TYPE_GENERIC, 0, ctypes.byref(found)):
        return None
    try:
        cred = found.contents
        blob = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize) if cred.CredentialBlobSize else b""
        return blob.decode("utf-8") or None
    except UnicodeDecodeError:  # written by another program
        return None
    finally:
        dll.CredFree(found)


def save(env_name: str, key: str) -> None:  # pragma: no cover - Windows only
    if not available():
        raise OSError("no key store on this system")
    data = key.encode("utf-8")
    if not 0 < len(data) <= MAX_KEY_BYTES:
        raise ValueError("the key is empty or too long to save")
    blob = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    cred = CREDENTIALW(
        Type=_CRED_TYPE_GENERIC,
        TargetName=PREFIX + env_name,
        CredentialBlobSize=len(data),
        CredentialBlob=ctypes.cast(blob, ctypes.POINTER(ctypes.c_ubyte)),
        Persist=_CRED_PERSIST_LOCAL_MACHINE,
        UserName=env_name,
    )
    if not _advapi32().CredWriteW(ctypes.byref(cred), 0):
        raise OSError(ctypes.get_last_error(), "Credential Manager did not save the key")


def forget(env_name: str) -> bool:  # pragma: no cover - Windows only
    """Delete the saved key; False when there was none."""
    if not available():
        return False
    if _advapi32().CredDeleteW(PREFIX + env_name, _CRED_TYPE_GENERIC, 0):
        return True
    code = ctypes.get_last_error()
    if code == ERROR_NOT_FOUND:
        return False
    raise OSError(code, "Credential Manager did not delete the key")
