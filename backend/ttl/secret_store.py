"""OS の資格情報ストアに秘密（OAuth の refresh_token など）をしまう。標準ライブラリだけで動く。

  Windows：資格情報マネージャー（汎用資格情報。advapi32 の CredWriteW / CredReadW / CredDeleteW を ctypes で呼ぶ）
  macOS  ：キーチェーン（security コマンド）
  そのほか：使えない（StoreUnavailable）。呼び出し側はファイルの token_path で動かす。

名前は "TTL/<name>"（例：TTL/gdrive/default）。値は文字列（JSON を入れる想定）。
Windows の汎用資格情報は 1 件 2560 バイトまで。
"""

from __future__ import annotations

import subprocess
import sys
from typing import Optional

PREFIX = "TTL/"
MAX_BLOB = 2560  # CRED_MAX_CREDENTIAL_BLOB_SIZE（5 * 512）


class StoreUnavailable(RuntimeError):
    """この OS では資格情報ストアを使えない。"""


def available() -> bool:
    return sys.platform == "win32" or sys.platform == "darwin"


def _target(name: str) -> str:
    return PREFIX + name


# ---- Windows ---------------------------------------------------------------------------

def _win():
    import ctypes
    from ctypes import wintypes

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    adv.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
    adv.CredWriteW.restype = wintypes.BOOL
    adv.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                              ctypes.POINTER(ctypes.POINTER(CREDENTIALW))]
    adv.CredReadW.restype = wintypes.BOOL
    adv.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    adv.CredDeleteW.restype = wintypes.BOOL
    adv.CredFree.argtypes = [ctypes.c_void_p]
    adv.CredFree.restype = None
    return ctypes, CREDENTIALW, adv


CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
ERROR_NOT_FOUND = 1168


def _win_write(name: str, value: str) -> None:
    ctypes, CREDENTIALW, adv = _win()
    blob = value.encode("utf-8")
    if len(blob) > MAX_BLOB:
        raise ValueError(f"secret_too_large:{len(blob)}")
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    cred = CREDENTIALW()
    cred.Type = CRED_TYPE_GENERIC
    cred.TargetName = _target(name)
    cred.Comment = "Tusk_ToxicLove"
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE
    cred.UserName = "ttl"
    if not adv.CredWriteW(ctypes.byref(cred), 0):
        raise OSError(ctypes.get_last_error(), "CredWriteW failed")


def _win_read(name: str) -> Optional[str]:
    ctypes, CREDENTIALW, adv = _win()
    ptr = ctypes.POINTER(CREDENTIALW)()
    if not adv.CredReadW(_target(name), CRED_TYPE_GENERIC, 0, ctypes.byref(ptr)):
        err = ctypes.get_last_error()
        if err == ERROR_NOT_FOUND:
            return None
        raise OSError(err, "CredReadW failed")
    try:
        c = ptr.contents
        return bytes(c.CredentialBlob[: c.CredentialBlobSize]).decode("utf-8")
    finally:
        adv.CredFree(ptr)


def _win_delete(name: str) -> bool:
    ctypes, _, adv = _win()
    if adv.CredDeleteW(_target(name), CRED_TYPE_GENERIC, 0):
        return True
    err = ctypes.get_last_error()
    if err == ERROR_NOT_FOUND:
        return False
    raise OSError(err, "CredDeleteW failed")


# ---- macOS -----------------------------------------------------------------------------

def _mac(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["security", *args], capture_output=True, text=True)


def _mac_write(name: str, value: str) -> None:
    r = _mac(["add-generic-password", "-U", "-s", "Tusk_ToxicLove", "-a", _target(name), "-w", value])
    if r.returncode != 0:
        raise OSError(r.returncode, f"security add-generic-password failed: {r.stderr.strip()[:200]}")


def _mac_read(name: str) -> Optional[str]:
    r = _mac(["find-generic-password", "-s", "Tusk_ToxicLove", "-a", _target(name), "-w"])
    if r.returncode != 0:
        return None
    return r.stdout.rstrip("\n")


def _mac_delete(name: str) -> bool:
    return _mac(["delete-generic-password", "-s", "Tusk_ToxicLove", "-a", _target(name)]).returncode == 0


# ---- 入口 --------------------------------------------------------------------------------

def write(name: str, value: str) -> None:
    if sys.platform == "win32":
        return _win_write(name, value)
    if sys.platform == "darwin":
        return _mac_write(name, value)
    raise StoreUnavailable(sys.platform)


def read(name: str) -> Optional[str]:
    if sys.platform == "win32":
        return _win_read(name)
    if sys.platform == "darwin":
        return _mac_read(name)
    return None


def delete(name: str) -> bool:
    if sys.platform == "win32":
        return _win_delete(name)
    if sys.platform == "darwin":
        return _mac_delete(name)
    return False
