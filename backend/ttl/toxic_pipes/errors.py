"""ToxicPipes エラーコード定数（TTL docs/spec/08_error_codes.md 準拠）."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Tusk_core 共通コード
ERR_PATH_OUT_OF_SCOPE = "F042"  # Tools のパスが許可領域（キャラ記憶フォルダ）の外に出た

# TTL 記憶パイプ軽度問題コード（M221〜M229: 会話を止めずにモデル・呼び出し元へ通知）
WARN_LOG_WRITE_FAILED = "M221"       # sessions/<room_key>.md への追記失敗
WARN_CLIP_LIMIT_EXCEEDED = "M222"    # clipboard.md の1セッション上限超過
WARN_MEMORY_NOT_FOUND = "M223"       # read_memory の指定ファイルが存在しない
WARN_BOOKMARK_INDEX_BROKEN = "M224"  # associative_routes.json の読み込み・パース失敗
WARN_FULLTEXT_UNAVAILABLE = "M225"   # sqlite3 に FTS5 が無く、しおりの全文検索を使えない（Phase 1 だけで続ける）
# M226〜M229 は記憶まわりで使用済み（scratchpad / memgit）
WARN_SEMANTIC_UNAVAILABLE = "M230"   # しおりの意味検索を名指しで選んだのに使えない（キーが無い・fastembed が無い）
WARN_SEMANTIC_FAILED = "M231"        # 埋め込みの呼び出しに失敗した（その回は意味検索なしで続ける）


@dataclass(frozen=True)
class PipeResult:
    """各パイプの統一戻り値（LLM Tool 戻り値としてもそのまま dict 化可能）."""

    ok: bool
    code: str | None = None
    message: str = ""
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"ok": self.ok}
        if self.code is not None:
            payload["code"] = self.code
        if self.message:
            payload["message"] = self.message
        if self.data:
            payload.update(self.data)
        return payload
