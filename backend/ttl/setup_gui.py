"""`ttl setup`：本番 GUI の設定（キー）を開く。

1. 画面がもう開いていれば、そこで設定のキーを開かせる（gui.open イベント）
2. 開いていなければデスクトップアプリ（Tauri の殻）を `--settings keys` で立てる
3. どちらも無理なら None を返す（呼び出し側がターミナルで聞く。Headless CUI の道）

キーの保存は画面からも `keys.set`（keys.py）で、ここと同じ場所に入る。値は画面に返さない。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

APP = "tusk-toxiclove"


def desktop_app() -> Optional[Path]:
    """デスクトップアプリの場所。TTL_DESKTOP → ttl-core.exe の隣 → PATH → リポジトリのビルド先。"""
    exe = APP + (".exe" if os.name == "nt" else "")
    cands: list[Path] = []
    if os.environ.get("TTL_DESKTOP"):
        cands.append(Path(os.environ["TTL_DESKTOP"]))
    if os.environ.get("TTL_CORE_EXE"):  # 配布物の ttl-core.exe が自分の場所を入れてくる
        cands.append(Path(os.environ["TTL_CORE_EXE"]).parent / exe)
    found = shutil.which(APP)
    if found:
        cands.append(Path(found))
    repo = Path(__file__).resolve().parents[2] / "src-tauri" / "target"
    cands += [repo / "release" / exe, repo / "debug" / exe]
    return next((p for p in cands if p.is_file()), None)


def _has_display() -> bool:
    if os.name == "nt" or sys.platform == "darwin":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _launch(app: Path) -> None:
    args = [str(app), "--settings", "keys"]
    if os.name != "nt":
        subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return
    # ttl-core.exe は「閉じたら子を全部止める」Job に入っているので、抜けて立てる（抜けられない古い版は閉じるまで待つ）
    base = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen(args, creationflags=base | subprocess.CREATE_BREAKAWAY_FROM_JOB, close_fds=True)
    except OSError:
        subprocess.Popen(args, creationflags=base, close_fds=True).wait()


def run(port: Optional[int], remote_call: Callable[..., object], say: Callable[[str], None]) -> Optional[int]:
    """画面で開けたら 0、開けなかったら None。"""
    if port:
        try:
            shown = remote_call(port, "gui.open", {"view": "settings", "tab": "keys"}, timeout=10)
        except Exception:  # 古いカーネルなど。アプリを立てる方へ
            shown = 0
        if shown:
            say("画面の設定を開いた")
            return 0
    if not _has_display():
        return None
    app = desktop_app()
    if app is None:
        return None
    try:
        _launch(app)
    except OSError as exc:
        say(f"（アプリを起動できなかった: {exc}）")
        return None
    say("アプリの設定を開く")
    return 0
