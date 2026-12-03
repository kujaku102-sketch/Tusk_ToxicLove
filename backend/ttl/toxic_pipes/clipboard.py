"""Pipe 2: ClipboardPipe — 会話中に「絶対覚えたいこと」をピン留めする付箋パイプ."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re

from .errors import PipeResult, WARN_CLIP_LIMIT_EXCEEDED, WARN_LOG_WRITE_FAILED

_VALID_PRIORITIES = {"normal", "high"}
_TAG_SANITIZE_RE = re.compile(r"[^A-Za-z0-9_\-\u3040-\u30ff\u4e00-\u9fff]+")


@dataclass
class ClipboardPipe:
    """クリップボード（絶対覚えたいピン留め）パイプ.

    長期記憶（long_term_memory/）の書き換えは行わず、
    focus_cache/clipboard.md への追記のみを許可する。
    次回 distill 時に優先的に昇格・クリアされる前提。
    """

    char_dir: Path
    max_items_per_session: int = 20
    max_note_chars: int = 250
    _session_clip_count: int = 0

    def __post_init__(self) -> None:
        self.char_dir = Path(self.char_dir).resolve()
        self.clipboard_path = self.char_dir / "focus_cache" / "clipboard.md"

    def _ensure_clipboard_file(self) -> None:
        self.clipboard_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.clipboard_path.exists():
            header = (
                "# クリップボード（絶対覚えたいピン留め）\n\n"
                "> 会話中にピン留めされた重要事項。次回 distill で長期記憶へ優先昇格される。\n\n"
            )
            self.clipboard_path.write_text(header, encoding="utf-8")

    def remember(
        self,
        note: str,
        tag: str = "general",
        priority: str = "normal",
        *,
        timestamp: datetime | None = None,
    ) -> PipeResult:
        """重要事項を focus_cache/clipboard.md に1件追記する."""
        cleaned_note = " ".join(note.strip().splitlines()).strip()
        if not cleaned_note:
            return PipeResult(ok=False, message="note が空のため保存をスキップしました。")

        if self._session_clip_count >= self.max_items_per_session:
            return PipeResult(
                ok=False,
                code=WARN_CLIP_LIMIT_EXCEEDED,
                message=(
                    f"1セッションのクリップ上限（{self.max_items_per_session}件）に達しました。"
                    "次回 distill 後に再記録してください。"
                ),
            )

        truncated = False
        if len(cleaned_note) > self.max_note_chars:
            cleaned_note = cleaned_note[: self.max_note_chars - 1] + "…"
            truncated = True

        safe_tag = _TAG_SANITIZE_RE.sub("", tag.strip()) or "general"
        safe_priority = priority.strip().lower()
        if safe_priority not in _VALID_PRIORITIES:
            safe_priority = "normal"

        ts = (timestamp or datetime.now().astimezone()).strftime("%Y-%m-%d %H:%M")
        entry = f"- [{ts}] `[{safe_priority}][{safe_tag}]` {cleaned_note}\n"

        try:
            self._ensure_clipboard_file()
            with self.clipboard_path.open("a", encoding="utf-8") as fh:
                fh.write(entry)
            self._session_clip_count += 1
            return PipeResult(
                ok=True,
                message="クリップボードにピン留めしました。",
                data={
                    "path": "focus_cache/clipboard.md",
                    "tag": safe_tag,
                    "priority": safe_priority,
                    "truncated": truncated,
                    "session_count": self._session_clip_count,
                },
            )
        except OSError as exc:
            return PipeResult(
                ok=False,
                code=WARN_LOG_WRITE_FAILED,
                message=f"クリップボードの書き込みに失敗しました: {exc}",
            )

    def clear(self) -> None:
        """distill で長期記憶へ昇格し終えたら空に戻す（見出しだけ残す）."""
        if self.clipboard_path.exists():
            self.clipboard_path.unlink()
        self._ensure_clipboard_file()
        self._session_clip_count = 0

    def remove_entries(self, entries: list[str]) -> None:
        """渡した項目（distill で読んで昇格した分）だけを消す。読んだ後にピン留めされた分は残す."""
        if not self.clipboard_path.exists():
            self._ensure_clipboard_file()
            return
        from collections import Counter

        todo = Counter(e.strip() for e in entries if e.strip())
        kept: list[str] = []
        for line in self.clipboard_path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True):
            key = line.strip()
            if key.startswith("- [") and todo.get(key, 0) > 0:
                todo[key] -= 1
                continue
            kept.append(line)
        tmp = self.clipboard_path.with_name(self.clipboard_path.name + ".tmp")
        tmp.write_text("".join(kept), encoding="utf-8")
        tmp.replace(self.clipboard_path)
        self._session_clip_count = 0

    def read_recent_entries(self, limit: int = 8) -> list[str]:
        """プロンプト先頭への軽量注入用に、直近のピン留め項目を返す."""
        if not self.clipboard_path.exists() or limit <= 0:
            return []
        entries = [
            line.strip()
            for line in self.clipboard_path.read_text(encoding="utf-8", errors="replace").splitlines()
            if line.strip().startswith("- [")
        ]
        return entries[-limit:]
