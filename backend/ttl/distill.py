"""蒸留（docs/spec/04 §3）。オンデマンドモジュール：呼ばれた時だけ読み込む [A4]。

distillation_rule.md の5ステップ ＋ 表面ログを切る ＋ 裏の git に commit ＋（github 設定なら）push。
途中で失敗したら F221 で止め、手元メモは消さない（Step 5 より前で止まれば再実行できる）。
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Optional

from . import errors, memory
from .adapters import SessionSpec, one_shot
from .characters import Character

DISTILL_SYSTEM = """\
あなたは「{name}」本人として、自分の手元メモを日記と中期フォーカスへまとめ直す（蒸留する）。
次の規程に従う。

{rule}

クリップボード（ユーザーと「絶対覚える」と決めたピン留め）は、取りこぼさずに current_focus か日記へ移す。
移したらクリップボードは空になる。

出力は JSON だけ。前置きもコードブロックも付けない。形はこれ：
{{"diary": "日記の本文（{name}の口調で。感情が大きく動いた場面には [EMO: タグ] を付ける）",
  "current_focus": "current_focus.md の新しい全文（Markdown。進行中の案件・次回の約束・関係のフェーズを残す）"}}
"""

DISTILL_USER = """\
# 対象ルーム
{room_id}

# 今の current_focus.md
{focus}

# クリップボード（必ず残す）
{clips}

# 手元メモの未蒸留分
{buffer}
"""


def _parse_json(text: str) -> dict[str, Any]:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("JSON が見つからない")
    data = json.loads(text[start : end + 1])
    if not isinstance(data, dict) or not str(data.get("diary", "")).strip():
        raise ValueError("diary が空")
    return data


async def _generate(kernel: Any, char: Character, room_id: str, buffer: str, clips: list[str]) -> dict[str, Any]:
    rule = (char.focus / "distillation_rule.md")
    rule_text = rule.read_text(encoding="utf-8") if rule.exists() else "日記にまとめ、フォーカスを更新する。"
    focus_path = memory.current_focus_path(char)
    focus = focus_path.read_text(encoding="utf-8") if focus_path.exists() else ""
    try:
        adapter = kernel.adapters.get(char.adapter_for("work"))
        spec = SessionSpec(
            model=char.model_for("work"),
            model_kind="work",
            system_context=DISTILL_SYSTEM.format(name=char.display_name, rule=rule_text),
            options=dict(char.provider.get("options", {})),
        )
        raw = await one_shot(adapter, spec, DISTILL_USER.format(room_id=room_id, focus=focus, buffer=buffer,
                                                                 clips="\n".join(clips) or "（なし）"))
        return _parse_json(raw)
    except errors.TTLError as exc:
        raise errors.TTLError("F221", "distill", "generate", f"{exc.code}:{exc.reason}") from exc
    except (ValueError, json.JSONDecodeError) as exc:
        raise errors.TTLError("F221", "distill", "parse", str(exc)) from exc


def _write(char: Character, room_id: str, data: dict[str, Any]) -> Path:
    """Step 1-3：日記へ追記（感情タグは本文に入っている）して current_focus.md を差し替える。"""
    person = memory.target_person(char)
    diary = memory.append_diary(char, person, room_id, str(data["diary"]))
    new_focus = str(data.get("current_focus") or "").strip()
    if new_focus:
        memory.current_focus_path(char).write_text(new_focus + "\n", encoding="utf-8")
    return diary


async def distill(kernel: Any, char: Character, room_id: str, *, reason: str = "manual") -> Optional[Path]:
    """1キャラ × 1ルームの蒸留。未蒸留分が無ければ何もしない。成功したら日記のパスを返す。

    退避したままの分（sessions/archive/、status: pending）があれば古い順に1本ずつ先に蒸留し、
    最後に今の手元メモを蒸留する。1本ずつなので、途中で失敗しても済んだ分は済んだまま残る。
    """
    keep_raw = bool(kernel.settings.get("distill.keep_raw", True))
    try:
        keep_recent = max(0, int(kernel.settings.get("distill.keep_recent_turns", memory.RECENT_MAX)))
    except (TypeError, ValueError):
        keep_recent = memory.RECENT_MAX
    clips = memory.clipboard_entries(char)
    diary: Optional[Path] = None
    failure: Optional[errors.TTLError] = None
    try:
        for path in memory.pending_archives(char, room_id):
            buffer = memory.archive_buffer(path)
            if buffer:
                data = await _generate(kernel, char, room_id, buffer, clips)
                try:
                    diary = _write(char, room_id, data)
                    clips = _promote_clips(char, clips)
                except OSError as exc:
                    raise errors.TTLError("F221", "distill", "write", str(exc)) from exc
            try:
                memory.mark_archive_distilled(path, keep=keep_raw)
            except OSError as exc:
                raise errors.TTLError("F221", "distill", "archive", str(exc)) from exc
        buffer = memory.scratchpad_buffer(char, room_id)
        if buffer:
            data = await _generate(kernel, char, room_id, buffer, clips)
            try:
                diary = _write(char, room_id, data)
                # Step 5：手元メモを初期テンプレートへ（生ログは distilled として退避に残す）。
                # 昇格したクリップボードも空に戻す（ToxicPipes Phase 2）
                # v2.1：最後の3往復（distill.keep_recent_turns）は日時つきで残して、再開の一言目につなぐ
                if keep_raw:
                    memory.archive_scratchpad(char, room_id, status=memory.ARCHIVE_DISTILLED, keep_recent=keep_recent)
                else:
                    memory.reset_scratchpad(char, room_id, keep_recent=keep_recent)
                clips = _promote_clips(char, clips)
            except OSError as exc:
                raise errors.TTLError("F221", "distill", "write", str(exc)) from exc
    except errors.TTLError as exc:
        if diary is None:
            raise
        failure = exc  # 済んだ分の後始末はしてから止める
    if diary is None:
        return None

    try:
        # Step 4：state.json
        state = memory.load_state(char)
        state["last_chat_time"] = int(time.time())
        state["last_distill_time"] = int(time.time())
        state["boredom"] = 0.0
        state["curiosity_wait"] = 0.0
        memory.save_state(char, state)
    except OSError as exc:
        raise errors.TTLError("F221", "distill", "write", str(exc)) from exc

    # Step 6：表面ログを切る [E3]
    kernel.surface.cut()
    # セッションは蒸留したら作り直す [C4]。記憶パイプも（しおりの索引・クリップの数を数え直す）
    await kernel.drop_sessions(char.character_id, room_id)
    kernel.drop_pipes(char.character_id)
    # Step 7：裏の git に残して、そのキャラ（とグループ）に同期先があれば送る [D5]
    msg = f"memory(distill): {room_id} ({reason})"
    try:
        await kernel.memory_commit(char, msg)
    except errors.TTLError as exc:
        exc.record()
        kernel.notice(exc.marker)
    jobs = [("character", char.character_id)]
    room = kernel.rooms.get(room_id)
    if room is not None and room.kind == "group":
        jobs.append(("group", room_id))
    for scope, key in jobs:
        try:
            if kernel.memory_target(scope, key):
                await kernel.memory_target_sync(scope, key, msg)
        except errors.TTLError as exc:
            kernel.notice(exc.marker)
        except ValueError:
            pass
    if failure is not None:
        raise failure
    return diary


def _promote_clips(char: Character, clips: list[str]) -> list[str]:
    """クリップボードは最初に蒸留できた1本で昇格させて空に戻す。後の分には渡さない。"""
    if clips:
        memory.clear_clipboard(char)
    return []
