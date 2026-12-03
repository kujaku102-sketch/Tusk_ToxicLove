"""Pipe 1: AutoLogPipe — 入力と整形済み表面ログを機械的にセッションファイルへ追記する."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re
from typing import Callable, Optional

from .errors import PipeResult, WARN_LOG_WRITE_FAILED

_SAFE_ROOM_ID_RE = re.compile(r"^[\w-]{1,64}$")


def resolve_session_filename(room_id: str) -> str:
    """04_memory.md 準拠のセッションファイル名を返す.

    - 個チャ ("dm"、カーネルの "dm:<キャラID>"): "dm.md"（キャラごとのフォルダなので相手はユーザー1人）
    - "dm_<suffix>" が明示された場合はそのまま
    - グループルーム: "room_<room_id>.md"（":" や "/" は "_" に吸収する）
    """
    cleaned = room_id.strip()
    if not cleaned or cleaned == "dm" or cleaned.startswith("dm:"):
        return "dm.md"
    cleaned = re.sub(r"[:/\\]", "_", cleaned)
    if not _SAFE_ROOM_ID_RE.match(cleaned):
        raise ValueError(f"Invalid room_id: {room_id!r}")
    if cleaned.startswith("dm_") or cleaned.startswith("room_"):
        return f"{cleaned}.md"
    return f"room_{cleaned}.md"


_RESERVED_GROUP_RE = re.compile(r"^(dm|dm_.*|room_.*)$", re.IGNORECASE)


def is_reserved_group_id(room_id: str) -> bool:
    """グループIDに使えない名前か。

    "dm" / "dm_*" は個チャの手元メモ（dm.md・dm_*.md）と、"room_*" は別のグループ
    （例: "lab" → room_lab.md と "room_lab" → room_lab.md）と同じファイルになるので、
    グループを作る時に弾く。既にある有効な ID のファイル名は変えない。
    Windows はファイル名の大文字小文字を区別しないので、判定も区別しない。
    """
    return bool(_RESERVED_GROUP_RE.match(str(room_id or "").strip()))


@dataclass
class AutoLogPipe:
    """全メモ（機械自動ログ）パイプ.

    LLM の判断を挟まず、Python 側で毎ターンの入力（ユーザー・他エージェント）と
    整形済み表面出力を focus_cache/sessions/<room_key>.md へ追記する。
    """

    char_dir: Path
    room_id: str = "dm"
    char_name: str = "assistant"
    max_lines_before_rotate_hint: int = 500
    max_bytes_before_rotate_hint: int = 65536
    header: Optional[Callable[[], str]] = None  # 新しく作る時の見出し（TTL カーネルは手元メモのテンプレートを渡す）
    _turn_count: Optional[int] = None

    def __post_init__(self) -> None:
        self.char_dir = Path(self.char_dir).resolve()
        self.sessions_dir = self.char_dir / "focus_cache" / "sessions"
        self.log_path = self.sessions_dir / resolve_session_filename(self.room_id)

    def _ensure_log_file(self) -> None:
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        if not self.log_path.exists():
            if self.header is not None:
                self.log_path.write_text(self.header(), encoding="utf-8")
                return
            now = datetime.now().astimezone().isoformat(timespec="seconds")
            header = (
                f"---\n"
                f"room_id: \"{self.room_id}\"\n"
                f"started_at: \"{now}\"\n"
                f"status: \"active\"\n"
                f"---\n\n"
                f"# セッション手元メモ ({self.room_id})\n"
            )
            self.log_path.write_text(header, encoding="utf-8")

    def append_turn(
        self,
        *,
        user_text: str,
        reply_text: str,
        speaker: str = "user",
        other_messages: list[tuple[str, str]] | None = None,
        timestamp: datetime | None = None,
        turn_id: str = "",
    ) -> PipeResult:
        """1ターン分の入力と整形済み表面ログを追記する.

        turn_id を渡すと見出しに ``id=<turn_id>`` を足す（TTL カーネルの履歴の控えと1対1でつなぐ鍵）。
        """
        try:
            self._ensure_log_file()
            if self._turn_count is None:  # 再起動しても turn 番号が続くよう、既存の見出しを数える
                text = self.log_path.read_text(encoding="utf-8", errors="replace")
                self._turn_count = sum(1 for ln in text.splitlines() if ln.startswith("### ["))
            self._turn_count += 1
            ts = (timestamp or datetime.now().astimezone()).strftime("%Y-%m-%d %H:%M:%S")

            header = f"### [{ts}] turn={self._turn_count}" + (f" id={turn_id}" if turn_id else "")
            lines = [f"\n{header}\n"]
            if other_messages:
                for agent_name, msg in other_messages:
                    one_line = _normalize_single_block(msg)
                    if one_line:
                        lines.append(f"- **{agent_name}**: {one_line}\n")

            user_line = _normalize_single_block(user_text)
            reply_line = _normalize_single_block(reply_text)
            if user_line:
                lines.append(f"- **{speaker}**: {user_line}\n")
            if reply_line:
                lines.append(f"- **{self.char_name}**: {reply_line}\n")

            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.writelines(lines)

            needs_distill = self._check_rotation_threshold()
            return PipeResult(
                ok=True,
                data={
                    "path": str(self.log_path.relative_to(self.char_dir)).replace("\\", "/"),
                    "turn": self._turn_count,
                    "header": header,
                    "needs_distill_hint": needs_distill,
                },
            )
        except OSError as exc:
            return PipeResult(
                ok=False,
                code=WARN_LOG_WRITE_FAILED,
                message=f"セッションログの書き込みに失敗しました: {exc}",
            )

    def _check_rotation_threshold(self) -> bool:
        if not self.log_path.exists():
            return False
        if self.log_path.stat().st_size >= self.max_bytes_before_rotate_hint:
            return True
        with self.log_path.open("r", encoding="utf-8", errors="replace") as fh:
            line_count = sum(1 for _ in fh)
        return line_count >= self.max_lines_before_rotate_hint


def _normalize_single_block(text: str) -> str:
    """ログの視認性を保つため改行を最小限に整形する."""
    stripped = text.strip()
    if not stripped:
        return ""
    return " / ".join(line.strip() for line in stripped.splitlines() if line.strip())
