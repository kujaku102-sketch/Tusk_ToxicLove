"""Tusk_core 準拠のエラーコードとマーカー出力（docs/spec/08_error_codes.md）。

F は強制停止、M は記録して続行。マーカーは1行で出して直後に flush する。
"""

from __future__ import annotations

import sys
import time
import uuid
from pathlib import Path
from typing import Optional, TextIO

PROGRAM_ID = "TTL"

# 08_error_codes.md の表と同じ内容。番号を足す時は両方に書く。
CODES: dict[str, str] = {
    # 共通コード（Tusk_core）
    "F000": "unclassified",
    "F042": "path_safety_failure",
    "F182": "user_requested_stop",
    "M000": "unclassified",
    "M021": "retry_scheduled",
    "M040": "input_warning",
    "M180": "user_attention",
    # TTL 固有：強制停止
    "F600": "adapter_auth_failed",
    "F601": "adapter_unavailable",
    "F602": "model_not_found",
    "F603": "provider_fatal",
    "F604": "daily_token_limit",
    "F620": "memory_layout_invalid",
    "F621": "distill_failed",
    "F622": "memory_sync_failed",
    "F623": "memory_sync_setup_failed",
    "F640": "surface_log_write_failed",
    "F660": "api_bind_failed",
    "F680": "room_invalid",
    "F681": "turn_failed_unexpected",
    "F700": "secret_path_denied",
    # TTL 固有：軽度問題
    "M600": "rate_limited",
    "M601": "context_rotated",
    "M620": "distill_scheduled",
    "M621": "pipe_log_write_failed",
    "M622": "pipe_clip_limit_exceeded",
    "M623": "pipe_memory_not_found",
    "M624": "pipe_bookmark_index_broken",
    "M625": "pipe_fulltext_unavailable",
    "M626": "scratchpad_archived",
    "M627": "scratchpad_archive_failed",
    "M628": "memory_auto_merged",
    "M629": "memory_git_unavailable",
    "M630": "pipe_semantic_unavailable",
    "M631": "pipe_semantic_failed",
    "M632": "memory_sync_skipped",
    "M633": "memory_pull_slow",
    "M640": "filtered_text",
    "M641": "forced_split",
    "M642": "turn_meta_missing",
    "M643": "turn_meta_repaired",
    "M660": "extension_error",
    "M661": "api_origin_refused",
    "M662": "api_token_refused",
    # API キーの保存先（keys.py）
    "M670": "keys_store_unreadable",
    "M680": "a2a_hop_limit",
    "M681": "turn_cancelled",
    "M682": "tool_step_limit",
    "M602": "context_cache_unavailable",
    "M603": "context_precheck_distilled",
    "M604": "context_precheck_trimmed",
    "M605": "session_store_rebuilt",
    "M606": "auto_token_limit",
    "M700": "web_fetch_blocked",
    "M701": "web_search_failed",
    "M702": "image_generate_failed",
    "M703": "secret_path_refused",
    "M704": "secret_redacted",
    "M720": "reminder_fired_late",
    "M721": "reminder_os_schedule_failed",
    "M722": "reminder_os_notify_failed",
    "M730": "voice_transcribe_failed",
    # 書き換えの控え（changes.py）
    "F740": "change_revert_failed",
    "M740": "change_not_kept",
    "M741": "change_revert_conflict",
    # モデルの一覧（models.py）
    "M750": "model_list_failed",
    # 内蔵ブラウザ（browser.py）
    "M760": "browser_unavailable",
    "M761": "browser_op_failed",
    "M762": "browser_write_refused",
    # 中立ハブ（neutral_hub.py）
    "M770": "hub_model_unavailable",
    "M771": "hub_crawl_failed",
    # 許可の白リスト（permissions.py）
    "M780": "always_allow_added",
    # MCP クライアント（mcp_client.py）
    "M790": "mcp_server_failed",
    # 着脱可能モジュール（module_host.py）
    "F795": "module_disabled",
    "M794": "module_lifecycle_failed",
}

RUN_ID = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]

_issue_log: Optional[Path] = None
_stderr: TextIO = sys.stderr
_echo_minor = False


def configure(issue_log: Optional[Path], echo_minor: bool = False) -> None:
    """マーカーの書き出し先を決める。issue_log は runtime/issues.log。"""
    global _issue_log, _echo_minor
    _issue_log = issue_log
    _echo_minor = echo_minor
    if issue_log is not None:
        issue_log.parent.mkdir(parents=True, exist_ok=True)
        rotate_if_big(issue_log)


LOG_MAX_BYTES = 20_000_000


def rotate_if_big(path: Path, max_bytes: int = LOG_MAX_BYTES) -> bool:
    """起動時に、伸びすぎたログを <名前>.1<拡張子> へ回す（1世代だけ残す）。回したら True。"""
    try:
        if path.stat().st_size <= max_bytes:
            return False
        path.replace(path.with_name(path.stem + ".1" + path.suffix))
        return True
    except OSError:
        return False


def _clean(value: object) -> str:
    text = str(value).replace("\n", " ").replace("\r", " ").strip()
    return text.replace(" ", "_") if text else "-"


def _write(line: str, echo: bool) -> None:
    if _issue_log is not None:
        try:
            with _issue_log.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                fh.flush()
        except OSError:
            pass
    if echo:
        print(line, file=_stderr, flush=True)


def force_stop_line(code: str, component: str, step: str, reason: str) -> str:
    return (
        f"[TUSK_FORCE_STOP] code={code} program_id={PROGRAM_ID} run_id={RUN_ID} "
        f"component={_clean(component)} step={_clean(step)} reason={_clean(reason)}"
    )


def minor_line(code: str, component: str, step: str, target: str, detail: str) -> str:
    if code not in CODES or not code.startswith("M"):  # minor() と同じく、表に無い・F のコードは M000 に落とす
        code = "M000"
    return (
        f"[TUSK_MINOR_ISSUE] code={code} program_id={PROGRAM_ID} run_id={RUN_ID} "
        f"component={_clean(component)} step={_clean(step)} target={_clean(target)} detail={_clean(detail)}"
    )


def minor(code: str, component: str, step: str, target: str = "-", detail: str = "-") -> str:
    """軽度問題を記録して続行する。"""
    if code not in CODES or not code.startswith("M"):
        code = "M000"
    line = minor_line(code, component, step, target, detail)
    _write(line, _echo_minor)
    return line


class TTLError(Exception):
    """F コードを伴う停止。呼び出し側は catch して notice に変えるか、CUI なら非0で終わる。"""

    def __init__(self, code: str, component: str, step: str, reason: str):
        if code not in CODES or not code.startswith("F"):
            code = "F000"
        self.code = code
        self.component = component
        self.step = step
        self.reason = reason
        super().__init__(f"{code} {CODES[code]}: {reason}")

    @property
    def marker(self) -> str:
        return force_stop_line(self.code, self.component, self.step, self.reason)

    def record(self) -> str:
        _write(self.marker, False)
        return self.marker
