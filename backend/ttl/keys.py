"""API キーの安全な保存と読み込み（`ttl setup` / 設定画面用）。

キーは settings.json には絶対に書かない [A8]。
* Windows：ユーザーデータの keys.dpapi へ Windows DPAPI（CryptProtectData）で
  現在ユーザー専用に暗号化保存する（他人の HKCU\\Environment 環境変数を汚さない）。
  既存の環境変数および旧版で HKCU\\Environment に保存済みのキーは読み取りフォールバックで互換維持する。
* macOS / Linux：ユーザーデータの keys.env（権限 600）に書き、起動時に読む。
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
from pathlib import Path
from typing import Optional

KEYS: list[tuple[str, str]] = [
    ("GEMINI_API_KEY", "Gemini"),
    ("ANTHROPIC_API_KEY", "Claude"),
    ("DEEPSEEK_API_KEY", "DeepSeek"),
    ("OPENAI_API_KEY", "OpenAI / 互換"),
    ("OPENROUTER_API_KEY", "OpenRouter"),
]
KEY_NAMES = {name for name, _ in KEYS}

# 正式名が無い時だけ見る別名。他のツール用に別名で入れてあるキーをそのまま使えるように。
ALIASES: dict[str, tuple[str, ...]] = {
    "GEMINI_API_KEY": ("GOOGLE_API_KEY",),
    "ANTHROPIC_API_KEY": ("CLAUDE_API_KEY", "FORGE_ANTHROPIC_API_KEY"),
}


def mask(value: Optional[str]) -> str:
    if not value:
        return "未設定"
    return "設定済み（…" + value[-4:] + "）" if len(value) > 8 else "設定済み"


# ---------------------------------------------------------------- Windows DPAPI + レガシー読込互換

class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def dpapi_file(user_data: Path) -> Path:
    return user_data / "keys.dpapi"


def _dpapi_protect(raw: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(raw, len(raw))
    blob_in = _DataBlob(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = _DataBlob()
    if not crypt32.CryptProtectData(ctypes.byref(blob_in), "TTLKeys", None, None, None, 0, ctypes.byref(blob_out)):
        raise OSError("CryptProtectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _dpapi_unprotect(blob: bytes) -> bytes:
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(blob, len(blob))
    blob_in = _DataBlob(len(blob), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = _DataBlob()
    if not crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)):
        raise OSError("CryptUnprotectData failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


class _Unreadable(Exception):
    """keys.dpapi はあるのに読めない（壊れた・別の Windows ユーザーで暗号化された）。"""


def _dpapi_load(path: Path) -> dict[str, str]:
    """無ければ {}。あるのに読めなければ _Unreadable。"""
    if not path.is_file():
        return {}
    try:
        raw = _dpapi_unprotect(path.read_bytes())
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise _Unreadable(f"{type(exc).__name__}: {exc}") from exc
    if not isinstance(data, dict):
        raise _Unreadable("not_a_dict")
    return {k: str(v) for k, v in data.items() if k in KEY_NAMES and v}


def _dpapi_read_all(path: Path) -> dict[str, str]:
    try:
        return _dpapi_load(path)
    except _Unreadable:
        return {}


def _dpapi_write(path: Path, name: str, value: Optional[str]) -> None:
    try:
        data = _dpapi_load(path)
    except _Unreadable as exc:
        # 黙って空から書き直すと他のキーが消える。元のファイルは消さずに退けておく（元のユーザーなら戻せる）
        import time

        from . import errors

        aside = path.with_name(f"{path.name}.unreadable-{time.strftime('%Y%m%d-%H%M%S')}")
        os.replace(path, aside)
        errors.minor("M670", "keys", "dpapi_read", path.name, f"moved_to={aside.name} {str(exc)[:120]}")
        data = {}
    if value:
        data[name] = value
    else:
        data.pop(name, None)
    path.parent.mkdir(parents=True, exist_ok=True)
    blob = _dpapi_protect(json.dumps(data, ensure_ascii=False).encode("utf-8"))
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(blob)
    os.replace(tmp, path)


def _win_read_legacy(name: str) -> Optional[str]:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            value, _ = winreg.QueryValueEx(k, name)
            return str(value) or None
    except OSError:
        return None


def _win_delete_legacy(name: str) -> None:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, name)
    except OSError:
        pass


# ---------------------------------------------------------------- ファイル（Windows 以外）

def keys_file(user_data: Path) -> Path:
    return user_data / "keys.env"


def _file_read_all(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.strip() in KEY_NAMES and v.strip():
            out[k.strip()] = v.strip()
    return out


def _file_write(path: Path, name: str, value: Optional[str]) -> None:
    data = _file_read_all(path)
    if value:
        data[name] = value
    else:
        data.pop(name, None)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("# ttl setup が書いたファイル。リポジトリに入れない・人に渡さない。\n")
        for k, v in data.items():
            fh.write(f"{k}={v}\n")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


# ---------------------------------------------------------------- 入口

def _use_windows() -> bool:
    return sys.platform == "win32" and not os.environ.get("TTL_KEYS_FILE_BACKEND")


def stored(name: str, user_data: Path) -> Optional[str]:
    """保存先に入っている値（環境変数は見ない）。Windows は DPAPI → 旧レジストリの順に読む。"""
    if _use_windows():
        return _dpapi_read_all(dpapi_file(user_data)).get(name) or _win_read_legacy(name)
    return _file_read_all(keys_file(user_data)).get(name)


def save(name: str, value: Optional[str], user_data: Path) -> None:
    """保存して、このプロセスの環境変数にも入れる。value が空なら消す。"""
    if name not in KEY_NAMES:
        raise ValueError(f"知らないキー: {name}")
    value = (value or "").strip() or None
    if _use_windows():
        _dpapi_write(dpapi_file(user_data), name, value)
        if value is None:
            _win_delete_legacy(name)
    else:
        _file_write(keys_file(user_data), name, value)
    if value:
        os.environ[name] = value
    else:
        os.environ.pop(name, None)


def load_into_env(user_data: Path) -> list[str]:
    """環境変数に無いキーだけ、保存先から読んで入れる。入れた名前を返す。"""
    loaded = []
    for name, _ in KEYS:
        if os.environ.get(name):
            continue
        value = stored(name, user_data) or _from_alias(name)
        if value:
            os.environ[name] = value
            loaded.append(name)
    return loaded


def _from_alias(name: str) -> Optional[str]:
    for alias in ALIASES.get(name, ()):
        value = os.environ.get(alias) or (_win_read_legacy(alias) if _use_windows() else None)
        if value and value.strip():
            return value.strip()
    return None


def where(user_data: Path) -> str:
    if _use_windows():
        return f"Windows DPAPI 暗号化 ({dpapi_file(user_data)})"
    return str(keys_file(user_data))
