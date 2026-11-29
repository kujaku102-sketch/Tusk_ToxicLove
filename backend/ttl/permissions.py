"""許可の白リスト（プログラム・サイト・フォルダ）と開発者モード（docs/spec/13_permissions.md）。

* プログラム：tools.run_cmd.allowlist（前からある一覧。承認画面の「npm を常に許可」で名前が足される）
* サイト：browser.allow_sites（内蔵ブラウザで押す・入れる前に聞かないサイト。example.com なら sub.example.com も）
* フォルダ：tools.files.allow_dirs（ワークスペースの外で触っていいフォルダ。既定は空＝外は聞く）
* 開発者モード：permissions.developer_mode。聞かずに全部通す（鍵の置き場・.env など秘密の場所だけはそのまま守る）

Chat でも Work でも同じ。Work は強いモデルに切り替えるだけ（2026-11-28 文豪）。
"""

from __future__ import annotations

import shlex
import urllib.parse
from pathlib import Path
from typing import Any, Iterable, Optional

# 「常に許可」を出さないプログラム。シェル・インタプリタを丸ごと許すと、中で何でも走るので毎回聞く
NO_ALWAYS_PROGRAMS = {"cmd", "powershell", "pwsh", "bash", "sh", "zsh", "fish", "wsl", "sudo", "su", "env",
                      "python", "python3", "py", "node", "deno", "bun", "perl", "ruby", "php", "cscript", "wscript",
                      "rm", "del", "rmdir", "rd", "format", "mkfs", "dd", "shutdown", "reg", "runas"}

# ワークスペースの外で、聞く前に止めるフォルダ（鍵・資格情報の置き場。secret_guard の並びに足す分）
OUTSIDE_DENIED_SEGMENTS = {".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".config/gcloud"}

KEYS = {
    "program": "tools.run_cmd.allowlist",
    "site": "browser.allow_sites",
    "folder": "tools.files.allow_dirs",
    "mcp": "mcp.allow_servers",
}


def normalize_program(head: str) -> str:
    """先頭の語からプログラム名だけ（パス・.exe/.cmd/.bat/.com を落とす）。"""
    name = str(head or "").strip("\"'").replace("\\", "/").rsplit("/", 1)[-1]
    low = name.lower()
    for ext in (".exe", ".cmd", ".bat", ".com"):
        if low.endswith(ext):
            return name[: -len(ext)]
    return name


def outside_denied(target: Path) -> Optional[str]:
    """外のパスが鍵の置き場（~/.ssh など）の中なら、その名前。"""
    parts = [p.lower() for p in target.parts]
    joined = "/".join(parts)
    for seg in OUTSIDE_DENIED_SEGMENTS:
        if "/" in seg:
            if f"/{seg}/" in f"/{joined}/":
                return seg
        elif seg in parts:
            return seg
    return None


def program_of(command: str) -> Optional[str]:
    """コマンドの先頭のプログラム名（パス・.exe は落とす）。「常に許可」を出せない時は None。"""
    if not command or any(ch in set(";&|<>`$()\n\r^%") for ch in command):
        return None
    try:
        head = shlex.split(command, posix=False)[0].strip("\"'")
    except (ValueError, IndexError):
        return None
    name = normalize_program(head)
    if not name or name.lower() in NO_ALWAYS_PROGRAMS:
        return None
    return name


def site_of(url: Optional[str]) -> Optional[str]:
    """URL のホスト（www. は落とす）。http(s) 以外は None。"""
    try:
        parts = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    host = parts.hostname.lower()
    return host[4:] if host.startswith("www.") else host


def site_allowed(url: Optional[str], sites: Iterable[str]) -> bool:
    host = site_of(url)
    if not host:
        return False
    for s in sites or []:
        s = str(s).strip().lower().lstrip(".")
        if s.startswith("www."):
            s = s[4:]
        if s and (host == s or host.endswith("." + s)):
            return True
    return False


def folder_of(target: Path) -> Path:
    """「このフォルダを常に許可」で足すフォルダ。ディレクトリならそれ、ファイル（まだ無いものも）なら親。"""
    return target if target.is_dir() else target.parent


def inside(target: Path, roots: Iterable[Any]) -> Optional[Path]:
    """target が roots のどれかの中（かそのもの）なら、そのフォルダを返す。"""
    t = target.resolve()
    for r in roots or []:
        try:
            rp = Path(str(r)).expanduser().resolve()
        except (OSError, RuntimeError):
            continue
        if t == rp or rp in t.parents:
            return rp
    return None


def add(settings: Any, kind: str, value: str) -> bool:
    """白リストに足す（同じものがあれば足さない）。足したら True。"""
    key = KEYS.get(kind)
    value = str(value or "").strip()
    if not key or not value:
        return False
    cur = list(settings.get(key) or [])
    same = (lambda a: a.lower() == value.lower()) if kind != "program" else (lambda a: a == value)
    if any(same(str(x)) for x in cur):
        return False
    settings.set(key, cur + [value])
    return True
