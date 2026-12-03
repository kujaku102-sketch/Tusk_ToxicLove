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

from . import errors, memory, turn_meta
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
  "current_focus": "current_focus.md の新しい全文（Markdown。進行中の案件・次回の約束・関係のフェーズを残す）",
  "affection_delta": 0.0}}
（affection_delta は規程で指示がある時だけ -0.05〜+0.05 の範囲で動かす。通常は 0.0）
"""

DISTILL_USER = """\
# 対象ルーム
{room_id}

# 今の current_focus.md
{focus}

# クリップボード（必ず残す）
{clips}

# サバスちゃん経由の最近の話題（たまたま目に入った他所の話）
{hub_seeds}

# 手元メモの未蒸留分
{buffer}
"""


def _recent_hub_seeds(kernel: Any, char: Optional[Character] = None, room_id: str = "", limit: int = 8) -> str:
    """サバスちゃん（中立ハブ）が前回の蒸留より後に集めたシードを短く整形する。無ければ「（なし）」。

    Heartbeat と同じ規則で絞る：PRIVATE_CORE（会話・inbox・GitHub など）は、個チャで解禁済みのキャラの時だけ。
    グループや解禁前のキャラの日記に、よその部屋でユーザーが打った文が混ざらないように。
    """
    try:
        if not hasattr(kernel, "hub_enabled") or not kernel.hub_enabled():
            return "（なし）"
        seeds = list(kernel.hub.seeds() or [])
    except Exception:
        return "（なし）"
    private_ok = False
    since = 0.0
    if char is not None:
        try:
            state = memory.load_state(char)
        except Exception:
            state = {}
        room = kernel.rooms.get(room_id) if room_id and hasattr(kernel, "rooms") else None
        private_ok = getattr(room, "kind", "") == "private" and bool(state.get("private_mode_unlocked"))
        try:
            since = float(state.get("last_distill_time") or 0.0)
        except (TypeError, ValueError):
            since = 0.0
    from . import neutral_hub as nh

    now = time.time()
    picked: list[dict[str, Any]] = []
    for s in seeds:
        if s.get("scope") != "PUBLIC_SAFE" and not private_ok:
            continue
        if since and now - nh._age_days(s, now) * 86400.0 <= since:
            continue  # 前回の蒸留までに出ていたもの（毎回同じシードを読ませない）
        picked.append(s)
    lines: list[str] = []
    for s in picked[-limit:]:
        src = str(s.get("source") or "").strip()
        title = str(s.get("topic") or s.get("title") or "").strip()
        excerpt = str(s.get("summary") or s.get("excerpt") or "").strip().replace("\n", " ")[:180]
        head = f"[{src}] {title}" if src and title else (title or src or "話題")
        lines.append(f"- {head}: {excerpt}" if excerpt else f"- {head}")
    return "\n".join(lines) or "（なし）"


def _repair_json_strings(body: str) -> str:
    """JSON 文字列リテラル内の生改行や未エスケープの内部ダブルクォートを救済する。"""
    out: list[str] = []
    in_str = False
    esc = False
    n = len(body)
    for i, ch in enumerate(body):
        if esc:
            out.append(ch)
            esc = False
            continue
        if ch == "\\" and in_str:
            out.append(ch)
            esc = True
            continue
        if ch == '"':
            if not in_str:
                in_str = True
                out.append(ch)
            else:
                # 次の非空白文字が JSON の区切り（: , } ]）なら閉じクォート、そうでなければ本文内の裸の " とみなしてエスケープ
                j = i + 1
                while j < n and body[j] in " \t\r\n":
                    j += 1
                nxt = body[j] if j < n else ""
                if nxt in (":", ",", "}", "]", ""):
                    in_str = False
                    out.append(ch)
                else:
                    out.append('\\"')
            continue
        if in_str and ch in ("\n", "\r", "\t"):
            out.append("\\n" if ch == "\n" else ("\\r" if ch == "\r" else "\\t"))
            continue
        out.append(ch)
    return "".join(out)


def _parse_json(text: str) -> dict[str, Any]:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("JSON が見つからない")
    body = text[start : end + 1]
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        data = json.loads(_repair_json_strings(body))
    if not isinstance(data, dict) or not str(data.get("diary", "")).strip():
        raise ValueError("diary が空")
    return data


def _parse_affection_delta(data: dict[str, Any]) -> float:
    raw = data.get("affection_delta")
    if raw is None or isinstance(raw, bool):
        return 0.0
    try:
        return max(-0.05, min(0.05, float(raw)))
    except (TypeError, ValueError):
        return 0.0


async def _generate(kernel: Any, char: Character, room_id: str, buffer: str, clips: list[str]) -> dict[str, Any]:
    rule = (char.focus / "distillation_rule.md")
    rule_text = rule.read_text(encoding="utf-8") if rule.exists() else "日記にまとめ、フォーカスを更新する。"
    focus_path = memory.current_focus_path(char)
    focus = focus_path.read_text(encoding="utf-8") if focus_path.exists() else ""
    hub_seeds = _recent_hub_seeds(kernel, char, room_id)
    try:
        adapter = kernel.adapters.get(char.adapter_for("work"))
        opts = dict(char.provider.get("options", {}))
        opts.setdefault("response_mime_type", "application/json")
        spec = SessionSpec(
            model=char.model_for("work"),
            model_kind="work",
            system_context=DISTILL_SYSTEM.format(name=char.display_name, rule=rule_text),
            options=opts,
        )
        prompt = DISTILL_USER.format(
            room_id=room_id, focus=focus, buffer=buffer,
            clips="\n".join(clips) or "（なし）", hub_seeds=hub_seeds,
        )
        try:
            raw = await one_shot(adapter, spec, prompt)
            return _parse_json(raw)
        except (ValueError, json.JSONDecodeError):
            retry_prompt = (
                prompt
                + "\n\n【重要】直前の出力が壊れた JSON でした。文字列内の \" は必ず \\\" にエスケープし、"
                + "有効な1つの JSON オブジェクトだけを出力してください。"
            )
            raw2 = await one_shot(adapter, spec, retry_prompt)
            return _parse_json(raw2)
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
        fp = memory.current_focus_path(char)
        tmp = fp.with_name(fp.name + ".tmp")  # 途中で落ちても current_focus.md を半端にしない
        tmp.write_text(new_focus + "\n", encoding="utf-8")
        tmp.replace(fp)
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
    distill_aff_delta = 0.0
    try:
        for path in memory.pending_archives(char, room_id):
            buffer = memory.archive_buffer(path)
            if buffer:
                data = await _generate(kernel, char, room_id, buffer, clips)
                try:
                    diary = _write(char, room_id, data)
                    distill_aff_delta += _parse_affection_delta(data)
                    clips = _promote_clips(char, clips)
                except OSError as exc:
                    raise errors.TTLError("F221", "distill", "write", str(exc)) from exc
            try:
                memory.mark_archive_distilled(path, keep=keep_raw)
            except OSError as exc:
                raise errors.TTLError("F221", "distill", "archive", str(exc)) from exc
        # 読んだ時点の③を控えておき、片付けるのはそこまでだけにする（LLM を待つ間に足されたターンは③に残す）
        snapshot = memory.scratchpad_snapshot(char, room_id)
        buffer = memory.buffer_from_snapshot(snapshot)
        if buffer:
            data = await _generate(kernel, char, room_id, buffer, clips)
            try:
                diary = _write(char, room_id, data)
                distill_aff_delta += _parse_affection_delta(data)
                # Step 5：手元メモを初期テンプレートへ（生ログは distilled として退避に残す）。
                # 昇格したクリップボードも空に戻す（ToxicPipes Phase 2）
                # v2.1：最後の3往復（distill.keep_recent_turns）は日時つきで残して、再開の一言目につなぐ
                if keep_raw:
                    memory.archive_scratchpad(char, room_id, status=memory.ARCHIVE_DISTILLED,
                                              keep_recent=keep_recent, upto=snapshot)
                else:
                    memory.reset_scratchpad(char, room_id, keep_recent=keep_recent, upto=snapshot)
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
        tmpl = kernel._template_meta(char.character_id) if hasattr(kernel, "_template_meta") else None
        if distill_aff_delta and "affection" in state and turn_meta.affection_moves(char.meta, tmpl):
            # ♡ を OFF にしたキャラ・turn_meta.affection_delta=false のキャラは、モデルが値を返しても動かさない
            from . import affection as aff_mod
            cur_aff = float(state.get("affection") or 0.0)
            clamped_delta = max(-0.05, min(0.05, distill_aff_delta))
            state["affection"] = round(max(0.0, min(1.0, cur_aff + clamped_delta)), 4)
            aff_mod.follow_mode(state, aff_mod.levels(char.meta, tmpl))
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
    """クリップボードは最初に蒸留できた1本で昇格させて、読んだ分だけ消す。後の分には渡さない。

    蒸留の LLM を待つ間にピン留めされた分は読んでいないので残す（次の蒸留で昇格する）。"""
    if clips:
        memory.clear_clipboard(char, clips)
    return []
