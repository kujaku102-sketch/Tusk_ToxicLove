"""ファイルを作った会話窓の控え（右画面のファイル一覧で、横にそのルームのアイコンを出す）。

runtime/origins.json に、ワークスペースごと「相対パス → {room_id, speaker, ts}」で持つ。
- 作った時だけ付ける（あとで書き換えても変えない）。AI のツールでも、画面の新規作成でも付く。
- 改名・移動はついて行く、消したら外す。
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Optional

MAX_PER_WORKSPACE = 20_000


class OriginStore:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self._data: Optional[dict[str, dict[str, dict[str, Any]]]] = None

    @staticmethod
    def key(workspace: Path) -> str:
        return str(Path(workspace).resolve())

    def _load(self) -> dict[str, dict[str, dict[str, Any]]]:
        if self._data is None:
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                self._data = raw if isinstance(raw, dict) else {}
            except (OSError, ValueError):
                self._data = {}
        return self._data

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data or {}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    def all(self, workspace: Path) -> dict[str, dict[str, Any]]:
        with self.lock:
            return dict(self._load().get(self.key(workspace), {}))

    def mark(self, workspace: Path, rel: str, room_id: Optional[str], speaker: str) -> None:
        """作った時に呼ぶ。もう控えがあれば（移動してきた分など）そのまま。"""
        if not room_id or not rel:
            return
        with self.lock:
            ws = self._load().setdefault(self.key(workspace), {})
            if rel in ws:
                return
            if len(ws) >= MAX_PER_WORKSPACE:  # 古いものから捨てる
                for old in sorted(ws, key=lambda k: ws[k].get("ts", 0))[: len(ws) - MAX_PER_WORKSPACE + 1]:
                    del ws[old]
            ws[rel] = {"room_id": room_id, "speaker": speaker, "ts": time.time()}
            self._save()

    def move(self, workspace: Path, old: str, new: str) -> None:
        """ファイルでもフォルダでも。フォルダなら中身ごと付け替える。"""
        with self.lock:
            ws = self._load().get(self.key(workspace))
            if not ws:
                return
            moved = False
            for rel in list(ws):
                if rel == old or rel.startswith(old + "/"):
                    ws[new + rel[len(old):]] = ws.pop(rel)
                    moved = True
            if moved:
                self._save()

    def drop(self, workspace: Path, rel: str) -> None:
        with self.lock:
            ws = self._load().get(self.key(workspace))
            if not ws:
                return
            gone = [k for k in ws if k == rel or k.startswith(rel + "/")]
            for k in gone:
                del ws[k]
            if gone:
                self._save()
