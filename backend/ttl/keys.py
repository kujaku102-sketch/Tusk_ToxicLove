"""API キーの保存と読み込み（`ttl setup` 用）。

キーは環境変数で渡す方針 [A8] は変えない。この窓は「環境変数を手で設定する」手間を肩代わりするだけ。

* Windows：ユーザー環境変数（HKCU\\Environment）に書く。setx と同じ場所。
  開いているターミナルには反映されないので、起動時にここから読み直す。
* macOS / Linux：ユーザーデータの keys.env（権限 600）に書き、起動時に読む。

settings.json には絶対に書かない。既に環境変数が入っていれば、そちらを優先する。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

KEYS: list[tuple[str, str]] = [
    ("GEMINI_API_KEY", "Gemini（いろは）"),
    ("ANTHROPIC_API_KEY", "Claude"),
]
KEY_NAMES = {name for name, _ in KEYS}

# 正式名が無い時だけ見る別名。他のツール用に別名で入れてあるキーをそのまま使えるように。
# 読むだけで、正式名に書き写したりはしない（このプロセスの環境変数に入れるだけ）。
ALIASES: dict[str, tuple[str, ...]] = {
    "GEMINI_API_KEY": ("GOOGLE_API_KEY",),
    "ANTHROPIC_API_KEY": ("CLAUDE_API_KEY", "FORGE_ANTHROPIC_API_KEY"),
}


def mask(value: Optional[str]) -> str:
    if not value:
        return "未設定"
    return "設定済み（…" + value[-4:] + "）" if len(value) > 8 else "設定済み"


# ---------------------------------------------------------------- Windows

def _win_read(name: str) -> Optional[str]:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            value, _ = winreg.QueryValueEx(k, name)
            return str(value) or None
    except OSError:
        return None


def _win_write(name: str, value: Optional[str]) -> None:
    import ctypes
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
        if value:
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
        else:
            try:
                winreg.DeleteValue(k, name)
            except FileNotFoundError:
                pass
    # 新しく開くターミナルやアプリに変更を知らせる（setx と同じ）
    HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG = 0xFFFF, 0x1A, 0x2
    ctypes.windll.user32.SendMessageTimeoutW(
        HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment", SMTO_ABORTIFHUNG, 5000, None
    )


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
    """保存先に入っている値（環境変数は見ない）。"""
    if _use_windows():
        return _win_read(name)
    return _file_read_all(keys_file(user_data)).get(name)


def save(name: str, value: Optional[str], user_data: Path) -> None:
    """保存して、この プロセスの環境変数にも入れる。value が空なら消す。"""
    if name not in KEY_NAMES:
        raise ValueError(f"知らないキー: {name}")
    value = (value or "").strip() or None
    if _use_windows():
        _win_write(name, value)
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
        value = os.environ.get(alias) or (_win_read(alias) if _use_windows() else None)
        if value and value.strip():
            return value.strip()
    return None


def where(user_data: Path) -> str:
    if _use_windows():
        return "Windows のユーザー環境変数"
    return str(keys_file(user_data))
