"""ToxicPipes: Tusk_ToxicLove (TTL) 向け・超軽量ローカルMarkdown記憶パイプライン.

4本のパイプを1つのモデル非依存ファサード（ToxicPipes）として提供する:
1. AutoLogPipe      — 全メモ（機械自動ログ / focus_cache/sessions/<room_key>.md）
2. ClipboardPipe    — クリップボード（絶対覚えたいピン留め / focus_cache/clipboard.md）
3. MemoryReaderPipe — 記憶層を見る・持つ（完全 Read-Only / F042 境界防御）
4. BookmarkHintPipe — 記憶層に関連候補を出す（Pre-turn しおり出し装置。辞書 → 全文検索 → 意味検索）
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from .auto_log import AutoLogPipe, resolve_session_filename
from .bookmark_hint import BookmarkHint, BookmarkHintPipe
from .clipboard import ClipboardPipe
from .errors import (
    ERR_PATH_OUT_OF_SCOPE,
    PipeResult,
    WARN_BOOKMARK_INDEX_BROKEN,
    WARN_FULLTEXT_UNAVAILABLE,
    WARN_CLIP_LIMIT_EXCEEDED,
    WARN_LOG_WRITE_FAILED,
    WARN_MEMORY_NOT_FOUND,
    WARN_SEMANTIC_FAILED,
    WARN_SEMANTIC_UNAVAILABLE,
)
from .memory_reader import MemoryReaderPipe, safe_person_dirname
from .semantic import SemanticIndex, make_embedder

__all__ = [
    "ToxicPipes",
    "AutoLogPipe",
    "ClipboardPipe",
    "MemoryReaderPipe",
    "BookmarkHintPipe",
    "BookmarkHint",
    "PipeResult",
    "resolve_session_filename",
    "ERR_PATH_OUT_OF_SCOPE",
    "WARN_LOG_WRITE_FAILED",
    "WARN_CLIP_LIMIT_EXCEEDED",
    "WARN_MEMORY_NOT_FOUND",
    "WARN_BOOKMARK_INDEX_BROKEN",
    "WARN_FULLTEXT_UNAVAILABLE",
    "WARN_SEMANTIC_UNAVAILABLE",
    "WARN_SEMANTIC_FAILED",
    "SemanticIndex",
    "make_embedder",
]


class ToxicPipes:
    """4本の記憶パイプを束ねるモデル非依存ファサード.

    google-genai SDK の `tools=[pipes.read_memory, pipes.clip_remember]` にそのまま渡せるほか、
    Claude API 等他社アダプタからも同じ Python メソッドをラップして利用できる。
    """

    def __init__(
        self,
        char_dir: str | Path,
        *,
        room_id: str = "dm",
        char_name: str = "assistant",
        allowed_scopes: set[str] | None = None,
        max_hints: int = 3,
        max_read_lines: int = 80,
        max_read_chars: int = 2500,
        max_clips_per_session: int = 20,
        session_header: Callable[[], str] | None = None,
        denied_scopes: set[str] | None = None,
        semantic: SemanticIndex | None = None,
    ) -> None:
        self.char_dir = Path(char_dir).resolve()
        self.room_id = room_id
        self.char_name = char_name
        # ここに入れたスコープの記憶は、しおりにも read_memory にも出さない（例：グループでは {"PRIVATE_CORE"}）
        self.denied_scopes: set[str] = set(denied_scopes or ())

        self.auto_log = AutoLogPipe(
            char_dir=self.char_dir,
            room_id=room_id,
            char_name=char_name,
            header=session_header,
        )
        self.clipboard = ClipboardPipe(
            char_dir=self.char_dir,
            max_items_per_session=max_clips_per_session,
        )
        self.memory_reader = MemoryReaderPipe(
            char_dir=self.char_dir,
            max_lines=max_read_lines,
            max_chars=max_read_chars,
        )
        self.bookmark_hint = BookmarkHintPipe(
            char_dir=self.char_dir,
            max_hints=max_hints,
            allowed_scopes=allowed_scopes,
            semantic=semantic,
        )

    # --- Pre-turn フック (Pipe 4) ---

    def find_bookmark_hints(
        self,
        user_text: str,
        *,
        allowed_scopes: set[str] | None = None,
    ) -> list[BookmarkHint]:
        """ユーザー発言に対する関連記憶しおり候補を返す."""
        return self.bookmark_hint.find_hints(user_text, allowed_scopes=allowed_scopes,
                                             denied_scopes=self.denied_scopes)

    def inject_bookmark_hints(
        self,
        user_text: str,
        *,
        allowed_scopes: set[str] | None = None,
    ) -> str:
        """ヒット時のみ発言直前にしおり候補ブロックを差し込んだ文字列を返す."""
        return self.bookmark_hint.inject_into_prompt(user_text, allowed_scopes=allowed_scopes,
                                                     denied_scopes=self.denied_scopes)

    # --- LLM Function Calling 公開ツール (Pipe 2 & Pipe 3) ---

    def read_memory(
        self,
        path: str,
        start_line: int = 1,
        end_line: int = 40,
    ) -> dict[str, Any]:
        """キャラクターの記憶ファイルから指定範囲の行を読み取る（読み取り専用）.

        Args:
            path: キャラフォルダ基準の相対パス（例: "long_term_memory/people/..."）。
            start_line: 開始行（1始まり）。
            end_line: 終了行（1回の最大取得幅は80行に制限）。
        """
        self.memory_reader.denied_files = (
            self.bookmark_hint.files_in_scopes(self.denied_scopes) if self.denied_scopes else set()
        )
        self.memory_reader.denied_dirs, self.memory_reader.denied_except = self._group_private_dirs()
        return self.memory_reader.read_memory(path, start_line=start_line, end_line=end_line).to_dict()

    def _group_private_dirs(self) -> tuple[set[str], set[str]]:
        """グループ（PRIVATE_CORE を隠すルームで、個チャでないもの）では、route が無くても個チャの記憶を読ませない。

        * focus_cache/sessions/ の下（個チャの dm.md・ほかのルームの手元メモ・退避分）。そのルーム自身の手元メモだけは読める
        * long_term_memory/people/<active_target_person>/（個チャの相手の日記・プロフィール）
        """
        if "PRIVATE_CORE" not in self.denied_scopes:
            return set(), set()
        try:
            own = resolve_session_filename(self.room_id)
        except ValueError:
            own = ""
        if own.startswith("dm"):
            return set(), set()  # 個チャ（解禁前）は自分の部屋なので、ここでは絞らない
        dirs = {"focus_cache/sessions"}
        person = self._active_target_person()
        if person:
            dirs.add(f"long_term_memory/people/{person}")
        return dirs, ({f"focus_cache/sessions/{own}"} if own else set())

    def _active_target_person(self) -> str:
        import json

        try:
            state = json.loads((self.char_dir / "focus_cache" / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        person = state.get("active_target_person") if isinstance(state, dict) else None
        if not isinstance(person, str):
            return ""
        return safe_person_dirname(person)  # memory.diary_path と同じ決め方

    def clip_remember(
        self,
        note: str,
        tag: str = "general",
        priority: str = "normal",
    ) -> dict[str, Any]:
        """会話中の重要な約束・事実・決定事項をクリップボードにピン留めする.

        長期記憶の書き換えは行わず、次回 distill 時に優先的に昇格される。

        Args:
            note: 覚えておきたい内容（1〜2文、最大250文字）。
            tag: 分類タグ（例: "promise", "preference", "project", "emotion", "general"）。
            priority: "normal" または "high"。
        """
        return self.clipboard.remember(note=note, tag=tag, priority=priority).to_dict()

    # --- Post-turn フック (Pipe 1) ---

    def append_auto_log(
        self,
        *,
        user_text: str,
        reply_text: str,
        speaker: str = "user",
        other_messages: list[tuple[str, str]] | None = None,
        turn_id: str = "",
    ) -> dict[str, Any]:
        """1ターン分の入力と整形済み表面出力を機械的にセッションログへ追記する."""
        return self.auto_log.append_turn(
            user_text=user_text,
            reply_text=reply_text,
            speaker=speaker,
            other_messages=other_messages,
            turn_id=turn_id,
        ).to_dict()

    def clear_clipboard(self) -> None:
        """distill で長期記憶へ昇格し終えたクリップボードを空に戻す."""
        self.clipboard.clear()

    def recent_clipboard_block(self, limit: int = 8) -> str:
        """セッション先頭やシステム補助へ渡せる直近クリップボード一覧を返す."""
        entries = self.clipboard.read_recent_entries(limit=limit)
        if not entries:
            return ""
        return "[直近のクリップボード（絶対覚えるメモ）]\n" + "\n".join(entries)

    def get_llm_tools(self) -> list[Any]:
        """google-genai SDK の GenerateContentConfig(tools=...) にそのまま渡せる関数リスト."""
        return [self.read_memory, self.clip_remember]
