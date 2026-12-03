"""3層記憶の読み書き（docs/spec/04_memory.md）。

状態の書き換えはモデルに任せず、必ずここ（カーネルのコード）で行う。
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from .characters import Character
from .toxic_pipes import ClipboardPipe, resolve_session_filename, safe_person_dirname

BUFFER_MARK = "## バッファログ（未蒸留）"
HOT_MARK = "## ホット記憶索引（蒸留しても残る）"
SPILL_MARK = "## 本音ログ（蒸留しても残る）"
RECENT_MARK = "## 直前の生会話（蒸留しても残る）"
HOT_MAX = 12   # 読んだ記憶の場所。LRU で新しい順に12件
SPILL_MAX = 5  # 本音の不意打ち（raw_spillover）。新しい順に5件
RECENT_MAX = 3  # 蒸留の直前の生会話（v2.1）。古い順に3往復。時間をおいた一言目で声色をつなぐ
RECENT_LINE_CHARS = 200
STATE_RANGE_KEYS = ("boredom", "affection", "combat_focus", "curiosity_wait", "anxiety")


def room_key(room_id: str) -> str:
    """ルームIDから手元メモのファイル名を作る。dm:<id> → dm、それ以外 → room_<id>（決め方は ToxicPipes と同じ）。"""
    return resolve_session_filename(room_id)[: -len(".md")]


def clamp01(v: float) -> float:
    return max(0.0, min(1.0, float(v)))


# ---------------------------------------------------------------- 第1層：手元メモ（全メモ）
# 毎ターンの追記は ToxicPipes の AutoLogPipe（kernel._speak の後始末）。ここは見出し・読み出し・リセットだけ。

def scratchpad_path(char: Character, room_id: str) -> Path:
    return char.sessions_dir / f"{room_key(room_id)}.md"


def scratchpad_template(char: Character, room_id: str, *, hot: Optional[list[str]] = None,
                        spill: Optional[list[str]] = None, recent: Optional[list[str]] = None) -> str:
    """手元メモの雛形（scratchpad v2.1：①ホット索引 ②本音ログ と直前の生会話3往復は蒸留しても残し、③バッファだけ空に戻す）。"""
    state = load_state(char)
    return (
        f"# {char.display_name} 手元メモ（{room_id}）\n\n"
        "> ① ホット索引と ② 本音ログは蒸留しても残る。③ バッファは毎ターン全文を追記して、蒸留したら空に戻る。\n"
        "> 蒸留したら、③の最後の3往復だけ日時つきで「直前の生会話」に残す（日記にはもう入っているので蒸留し直さない）。\n\n"
        "## セッションメタデータ\n"
        f"- room_id: \"{room_id}\"\n"
        f"- target_person: \"{state.get('active_target_person', '')}\"\n"
        f"- private_mode_unlocked: {str(bool(state.get('private_mode_unlocked', False))).lower()}\n"
        f"- started_at: \"{datetime.now().astimezone().isoformat(timespec='seconds')}\"\n\n"
        f"{HOT_MARK}\n" + "".join(e.rstrip("\n") + "\n" for e in (hot or [])) + "\n"
        f"{SPILL_MARK}\n" + "".join(e.rstrip("\n") + "\n" for e in (spill or [])) + "\n"
        + (f"{RECENT_MARK}\n" + "".join(e.rstrip("\n") + "\n" for e in recent) + "\n" if recent else "")
        + f"{BUFFER_MARK}\n"
    )


def ensure_scratchpad(char: Character, room_id: str) -> Path:
    path = scratchpad_path(char, room_id)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(scratchpad_template(char, room_id), encoding="utf-8")
    return path


def read_scratchpad(char: Character, room_id: str) -> str:
    from . import turn_meta  # 前の版で剥がし損ねて③に残った <turn_meta> を、文脈・蒸留へ戻さない

    return turn_meta.scrub(ensure_scratchpad(char, room_id).read_text(encoding="utf-8"), strip=False)


def scratchpad_buffer(char: Character, room_id: str) -> str:
    """未蒸留分だけ返す。"""
    text = read_scratchpad(char, room_id)
    if BUFFER_MARK in text:
        text = text.split(BUFFER_MARK, 1)[1]
    return _clean_buffer_lines(text)


def _clean_buffer_lines(text: str) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("<!--")]
    return "\n".join(lines).strip()


def _raw_buffer_part(text: str) -> str:
    return text.split(BUFFER_MARK, 1)[1] if BUFFER_MARK in text else ""


def scratchpad_snapshot(char: Character, room_id: str) -> str:
    """蒸留に渡す時点の③（生のまま）。archive_scratchpad / reset_scratchpad の upto に渡すと、
    読んだ所までだけを片付け、LLM を待つ間に AutoLogPipe が足したターンは③に残す。"""
    path = scratchpad_path(char, room_id)
    if not path.exists():
        return ""
    return _raw_buffer_part(path.read_text(encoding="utf-8"))


def buffer_from_snapshot(snapshot: str) -> str:
    """scratchpad_snapshot の中身を scratchpad_buffer と同じ形（未蒸留分のテキスト）にする。"""
    from . import turn_meta

    return _clean_buffer_lines(turn_meta.scrub(snapshot, strip=False))


def _unread_tail(current_raw: str, snapshot: str) -> str:
    """今の③から、snapshot を読んだ後に足された分だけを返す。

    AutoLogPipe は追記だけなので、ふつうは今の③が snapshot で始まる。始まらない時（途中で書き換わった）は
    行単位で、snapshot に無い行だけを残す（読んでいない行は捨てない）。
    """
    if current_raw.startswith(snapshot):
        return current_raw[len(snapshot):]
    from collections import Counter

    seen = Counter(snapshot.splitlines())
    rest: list[str] = []
    for ln in current_raw.splitlines():
        if seen.get(ln, 0) > 0:
            seen[ln] -= 1
            continue
        rest.append(ln)
    return ("\n".join(rest) + "\n") if rest else ""


_TURN_HEAD_RE = re.compile(r"^### \[[^\]]*\] turn=\d+")
_TURN_LINE_RE = re.compile(r"^- \*\*(.+?)\*\*: (.*)$")


def scratchpad_turn_blocks(char: Character, room_id: str) -> list[tuple[str, list[tuple[str, str]]]]:
    """③バッファを1ターンずつ（見出し, [(名前, 発言), ...]）に分けて返す。古い順。

    見出しは AutoLogPipe が書く「### [日時] turn=N id=<turn_id>」。履歴の控え（SessionStore）はこの見出しで
    1対1につなぐ（docs/spec/11 §6）。見出しの無い前の形の行は数えない。
    """
    path = scratchpad_path(char, room_id)
    if not path.exists():
        return []
    from . import turn_meta

    return _turn_blocks_from_text(path.read_text(encoding="utf-8", errors="replace"))


def _turn_blocks_from_text(text: str) -> list[tuple[str, list[tuple[str, str]]]]:
    from . import turn_meta

    text = turn_meta.scrub(text, strip=False)
    if BUFFER_MARK in text:
        text = text.split(BUFFER_MARK, 1)[1]
    blocks: list[tuple[str, list[tuple[str, str]]]] = []
    for line in text.splitlines():
        line = line.rstrip()
        if _TURN_HEAD_RE.match(line):
            blocks.append((line, []))
            continue
        m = _TURN_LINE_RE.match(line)
        if m and blocks:
            blocks[-1][1].append((m.group(1), m.group(2)))
    return blocks


def recent_entries(blocks: list[tuple[str, list[tuple[str, str]]]]) -> list[str]:
    """③のターン（scratchpad_turn_blocks）を「- [YYYY-MM-DD HH:MM] 名前: 発言」の1件ずつにする（直前の生会話用）。"""
    out = []
    for header, lines in blocks:
        if not lines:
            continue
        m = re.match(r"^### \[([^\]]*)\]", header)
        stamp = (m.group(1) if m else "")[:16]
        body = [f"{name}: {' '.join(text.split())[:RECENT_LINE_CHARS]}" for name, text in lines]
        out.append(f"- [{stamp}] " + body[0] + "".join("\n  " + b for b in body[1:]))
    return out


def reset_scratchpad(char: Character, room_id: str, *, keep_recent: int = RECENT_MAX,
                     upto: Optional[str] = None) -> None:
    """バッファだけ空に戻す。ホット索引と本音ログはそのまま残す（scratchpad v2.0）。

    v2.1：空にする前に、③の最後の keep_recent 往復を日時つきで「直前の生会話」へ移す（足りない分は前の回の分で埋める）。
    upto（scratchpad_snapshot の値）を渡すと、そこまでだけを片付けて、後から足された分は③に残す。
    """
    path = scratchpad_path(char, room_id)
    current = path.read_text(encoding="utf-8") if path.exists() else ""
    hot, spill, recent = _kept_sections(current) if current else ([], [], [])
    tail = ""
    if upto is None:
        consumed = current
    else:
        consumed = BUFFER_MARK + upto
        tail = _unread_tail(_raw_buffer_part(current), upto)
    n = max(0, int(keep_recent))
    recent = (recent + recent_entries(_turn_blocks_from_text(consumed)))[-n:] if n else []
    path.parent.mkdir(parents=True, exist_ok=True)
    body = scratchpad_template(char, room_id, hot=hot, spill=spill, recent=recent)
    if tail.strip():
        body += tail.lstrip("\n") if tail.endswith("\n") else tail.lstrip("\n") + "\n"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(path)


def _section_entries(text: str, mark: str) -> list[str]:
    """見出し mark の下にある箇条書き（「- 」で始まる行と、その下の字下げした行を1件）を返す。"""
    if mark not in text:
        return []
    body = text.split(mark, 1)[1]
    entries: list[str] = []
    for line in body.splitlines():
        if line.startswith("## "):
            break
        if line.startswith("- "):
            entries.append(line)
        elif line.startswith((" ", "\t")) and line.strip() and entries:
            entries[-1] += "\n" + line
    return entries


def _kept_sections(text: str) -> tuple[list[str], list[str], list[str]]:
    from . import turn_meta

    text = turn_meta.scrub(text, strip=False)
    head = text.split(BUFFER_MARK, 1)[0] if BUFFER_MARK in text else text  # ③の中の同じ見出しは拾わない
    return _section_entries(head, HOT_MARK), _section_entries(head, SPILL_MARK), _section_entries(head, RECENT_MARK)


def _rewrite_kept(char: Character, room_id: str, hot: list[str], spill: list[str],
                  recent: Optional[list[str]] = None) -> None:
    """①②だけ書き換えて、メタデータと③バッファはそのまま残す。前の形（①②が無い）の手元メモにも足す。"""
    path = ensure_scratchpad(char, room_id)
    text = path.read_text(encoding="utf-8")
    if BUFFER_MARK in text:
        head, buffer = text.split(BUFFER_MARK, 1)
    else:
        head, buffer = text, "\n"
    if recent is None:
        recent = _section_entries(head, RECENT_MARK)
    for mark in (HOT_MARK, SPILL_MARK, RECENT_MARK):
        if mark in head:
            head = head.split(mark, 1)[0]
    head = head.rstrip("\n") + "\n\n"
    kept = (f"{HOT_MARK}\n" + "".join(e + "\n" for e in hot) + "\n"
            f"{SPILL_MARK}\n" + "".join(e + "\n" for e in spill) + "\n"
            + (f"{RECENT_MARK}\n" + "".join(e + "\n" for e in recent) + "\n" if recent else ""))
    tmp = path.with_suffix(".tmp")
    tmp.write_text(head + kept + BUFFER_MARK + buffer, encoding="utf-8")
    tmp.replace(path)


def record_hot_index(char: Character, room_id: str, ref: str, summary: str = "") -> None:
    """読んだ記憶の場所を①ホット索引の一番上へ積む。同じ場所はまた上へ繰り上げる。HOT_MAX 件まで。"""
    ref = (ref or "").strip()
    if not ref:
        return
    path = ensure_scratchpad(char, room_id)
    hot, spill, _recent = _kept_sections(path.read_text(encoding="utf-8"))
    base = ref.split("#", 1)[0]
    hot = [e for e in hot if not re.search(r"`" + re.escape(base) + r"(#[^`]*)?`", e)]  # 同じファイルは繰り上げ
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    line = f"- [{stamp}] `{ref}`" + (f" — {summary.strip()[:80]}" if summary and summary.strip() else "")
    _rewrite_kept(char, room_id, [line] + hot[: HOT_MAX - 1], spill)


def record_spillover(char: Character, room_id: str, *, content: str, trigger: str = "",
                     refs: Optional[list[str]] = None) -> None:
    """本音の不意打ち（[EV: raw_spillover]）を、索引＋きっかけ＋中身ごと②本音ログへ。SPILL_MAX 件まで。"""
    content = " ".join((content or "").split())
    if not content:
        return
    path = ensure_scratchpad(char, room_id)
    hot, spill, _recent = _kept_sections(path.read_text(encoding="utf-8"))
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    idx = " / ".join(f"`{r}`" for r in (refs or []) if r) or "（なし）"
    entry = f"- [{stamp}] 索引: {idx}"
    if trigger and trigger.strip():
        entry += "\n  - きっかけ: " + " ".join(trigger.split())[:120]
    entry += "\n  - 内容: " + content[:400]
    _rewrite_kept(char, room_id, hot, [entry] + spill[: SPILL_MAX - 1])


def scratchpad_kept_text(char: Character, room_id: str, *, with_recent: bool = True) -> str:
    """①ホット索引と②本音ログ（毎ターンの文脈に入れる分）。どちらも空なら空文字。

    with_recent：蒸留の直前の生会話（v2.1、日時つき）も足す。会話履歴がまだ無い時（再起動・別の端末・蒸留の直後）用。
    """
    path = scratchpad_path(char, room_id)
    if not path.exists():
        return ""
    hot, spill, recent = _kept_sections(path.read_text(encoding="utf-8"))
    parts = []
    if hot:
        parts.append("# ホット記憶索引（最近読んだ記憶の場所。中身が要る時は read_memory）\n" + "\n".join(hot))
    if spill:
        parts.append("# 本音ログ（前にこぼした本音。蒸留しても残してある）\n" + "\n".join(spill))
    if recent and with_recent:
        parts.append("# 直前の生会話（前に話した最後の3往復。日時つき。この声色と経過時間のまま続ける）\n"
                     + "\n".join(recent))
    return "\n\n".join(parts)


def all_room_ids_with_buffer(char: Character) -> list[str]:
    """未蒸留分（手元メモか、退避したまま蒸留していない分）があるルーム。"""
    out = []
    if not char.sessions_dir.is_dir():
        return out
    for p in sorted(char.sessions_dir.glob("*.md")):
        text = p.read_text(encoding="utf-8")
        rid = _room_id_from_scratchpad(text) or ("dm:" + char.character_id if p.stem == "dm" else p.stem)
        if scratchpad_buffer(char, rid) or pending_archives(char, rid):
            out.append(rid)
    for d in sorted(archive_root(char).glob("*")) if archive_root(char).is_dir() else []:
        for p in sorted(d.glob("*.md")):
            text = p.read_text(encoding="utf-8")
            rid = _room_id_from_scratchpad(text)
            if rid and rid not in out and _archive_status(text) == ARCHIVE_PENDING:
                out.append(rid)
                break
    return out


# ---------------------------------------------------------------- 第1層：退避（sessions/archive/）
# 全メモが閾値を超えたのに蒸留できなかった時、未蒸留分をまるごと退避して手元メモを空に戻す
# （status: pending）。次の蒸留で古い順に1本ずつ蒸留して status: distilled にする。
# 蒸留できた手元メモも、捨てずに distilled として残す（distill.keep_raw が false なら捨てる）。

ARCHIVE_PENDING = "pending"
ARCHIVE_DISTILLED = "distilled"


def archive_root(char: Character) -> Path:
    return char.sessions_dir / "archive"


def archive_dir(char: Character, room_id: str) -> Path:
    return archive_root(char) / room_key(room_id)


def _archive_status(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("- status:"):
            return line.split(":", 1)[1].strip().strip('"')
        if line == BUFFER_MARK:
            break
    return ""


def archive_status(path: Path) -> str:
    return _archive_status(path.read_text(encoding="utf-8"))


def pending_archives(char: Character, room_id: str) -> list[Path]:
    """退避したまま蒸留していない分。古い順。"""
    d = archive_dir(char, room_id)
    if not d.is_dir():
        return []
    return [p for p in sorted(d.glob("*.md")) if archive_status(p) == ARCHIVE_PENDING]


def archive_buffer(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    if BUFFER_MARK in text:
        text = text.split(BUFFER_MARK, 1)[1]
    return text.strip()


def archive_scratchpad(char: Character, room_id: str, *, status: str = ARCHIVE_PENDING,
                       keep_recent: int = RECENT_MAX, upto: Optional[str] = None) -> Optional[Path]:
    """手元メモの未蒸留分を sessions/archive/<room_key>/<日時>.md へ移して、手元メモを空に戻す。

    未蒸留分が無ければ何もしない。書けなかったら手元メモは消さない（OSError をそのまま上げる）。
    upto（scratchpad_snapshot の値）を渡すと、読んだ所までだけを退避し、後から足された分は③に残す。
    """
    buffer = scratchpad_buffer(char, room_id) if upto is None else buffer_from_snapshot(upto)
    if not buffer:
        return None
    now = datetime.now().astimezone()
    d = archive_dir(char, room_id)
    d.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    n = 1
    while (d / f"{stamp}-{n:02d}.md").exists():  # 同じ秒に2本できても名前順＝古い順になるように
        n += 1
    path = d / f"{stamp}-{n:02d}.md"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        f"# {char.display_name} 退避した全メモ（{room_id}）\n\n"
        f"- room_id: \"{room_id}\"\n"
        f"- status: {status}\n"
        f"- archived_at: \"{now.isoformat(timespec='seconds')}\"\n\n"
        f"{BUFFER_MARK}\n{buffer}\n",
        encoding="utf-8",
    )
    tmp.replace(path)
    reset_scratchpad(char, room_id, keep_recent=keep_recent, upto=upto)
    return path


def mark_archive_distilled(path: Path, *, keep: bool = True) -> None:
    """退避分を蒸留し終えた。keep=False なら消す。"""
    if not keep:
        path.unlink(missing_ok=True)
        return
    text = path.read_text(encoding="utf-8")
    text = text.replace(f"- status: {ARCHIVE_PENDING}\n", f"- status: {ARCHIVE_DISTILLED}\n", 1)
    _atomic_write_text(path, text)


def _atomic_write_text(path: Path, text: str) -> None:
    """tmp に書いてから置き換える（途中で落ちても元のファイルを半端にしない）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def scratchpad_over_limit(char: Character, room_id: str, *, max_lines: int = 500, max_bytes: int = 65536) -> bool:
    path = scratchpad_path(char, room_id)
    if not path.exists():
        return False
    if path.stat().st_size >= max_bytes:
        return True
    return len(path.read_text(encoding="utf-8", errors="replace").splitlines()) >= max_lines


def _room_id_from_scratchpad(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("- room_id:"):
            return line.split(":", 1)[1].strip().strip('"')
    return ""


# ---------------------------------------------------------------- 第2層：状態値

def load_state(char: Character) -> dict[str, Any]:
    try:
        return json.loads(char.state_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(char: Character, state: dict[str, Any]) -> None:
    for k in STATE_RANGE_KEYS:
        if k in state:
            state[k] = round(clamp01(state[k]), 4)
    ve = state.get("voice_emotion")
    if isinstance(ve, dict):
        state["voice_emotion"] = {
            k: round(clamp01(ve.get(k, 0.0)), 3)
            for k in ("joy", "anger", "sorrow", "fun")
            if k in ve
        }
    state["last_updated_iso"] = datetime.now().astimezone().isoformat(timespec="seconds")
    tmp = char.state_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(char.state_file)


def save_voice_emotion(char: Character, emo: dict[str, float]) -> None:
    """連続的な発声感情4値（0.0〜1.0）を state.json に引き継ぐ。"""
    state = load_state(char)
    state["voice_emotion"] = {
        k: round(clamp01(emo.get(k, 0.0)), 3) for k in ("joy", "anger", "sorrow", "fun")
    }
    save_state(char, state)


def apply_state_deltas(char: Character, ops: dict[str, tuple[str, float]]) -> dict[str, Any]:
    """会話由来の状態値デルタ（+/- / =）を 0.0〜1.0 の範囲だけで反映する。"""
    state = load_state(char)
    changed = False
    for k, (op, val) in ops.items():
        if k not in STATE_RANGE_KEYS:
            continue
        cur = float(state.get(k) or 0.0)
        if op == "+":
            nxt = cur + val
        elif op == "-":
            nxt = cur - val
        else:
            nxt = val
        state[k] = round(clamp01(nxt), 4)
        changed = True
    if changed:
        save_state(char, state)
    return state


def on_user_input(char: Character, template_meta: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """相手から入力があった瞬間に boredom / curiosity_wait を 0 に（state_simulation_rule §3）。

    好感度が ON のキャラ（character.json の affection）は、ここで affection を少し上げる（affection.grow）。
    """
    state = load_state(char)
    from . import affection

    if affection.levels(char.meta, template_meta):
        affection.start(state, char.meta, template_meta)
        affection.grow(state, affection.growth_rule(char.meta, template_meta))
        affection.follow_mode(state, affection.levels(char.meta, template_meta))
    state["boredom"] = 0.0
    state["curiosity_wait"] = 0.0
    state["last_chat_time"] = int(time.time())
    from .heartbeat import reset_on_input

    reset_on_input(state)  # Heartbeat：連投を数え直し、anxiety を下げて不安のモードを解く
    save_state(char, state)
    return state


def set_mode(char: Character, mode: str) -> None:
    state = load_state(char)
    if state.get("current_mode") != mode:
        state["current_mode"] = mode
        save_state(char, state)


EVENT_STATE_KEYS = (
    "events_cleared",
    "events_completed",
    "event_cooldowns",
    "pending_event",
    "event_flags",
    "jealous_sulk_active",
    "address_stage",
    "active_target_person",
    "user_name",
    "private_mode_unlocked",
    "burst_unlocked",
    "hyperfocus_topics",
    "candidate_topic_scores",
    "combat_focus",
)


def merge_event_state(char: Character, patch: dict[str, Any]) -> dict[str, Any]:
    """拡張機能から返されたイベント状態を state.json へ安全に反映する（docs/spec/10）。"""
    state = load_state(char)
    if not isinstance(patch, dict) or not patch:
        return state
    changed = False
    for key in EVENT_STATE_KEYS:
        if key not in patch:
            continue
        val = patch[key]
        if key == "events_cleared" and isinstance(val, list):
            merged: list[str] = list(state.get("events_cleared") or [])
            for item in val:
                s = str(item).strip()
                if s and s not in merged:
                    merged.append(s)
            if merged != state.get("events_cleared"):
                state["events_cleared"] = merged
                changed = True
        elif key == "events_completed" and isinstance(val, dict):
            cur_done = dict(state.get("events_completed") or {})
            for ek, ev in val.items():
                cur_done[str(ek)] = bool(ev)
            if cur_done != state.get("events_completed"):
                state["events_completed"] = cur_done
                changed = True
        elif key == "event_cooldowns" and isinstance(val, dict):
            cur = dict(state.get("event_cooldowns") or {})
            for ck, cv in val.items():
                try:
                    cur[str(ck)] = float(cv)
                except (TypeError, ValueError):
                    continue
            if cur != state.get("event_cooldowns"):
                state["event_cooldowns"] = cur
                changed = True
        elif key == "event_flags" and isinstance(val, dict):
            cur = dict(state.get("event_flags") or {})
            for fk, fv in val.items():
                if fv is None:
                    cur.pop(str(fk), None)
                else:
                    cur[str(fk)] = fv
            if cur != state.get("event_flags"):
                state["event_flags"] = cur
                changed = True
        elif key == "pending_event":
            if val is None or isinstance(val, dict):
                if state.get("pending_event") != val:
                    state["pending_event"] = val
                    changed = True
        elif key in ("jealous_sulk_active", "private_mode_unlocked", "burst_unlocked"):
            b = bool(val)
            if state.get(key) != b:
                state[key] = b
                changed = True
        elif key in ("address_stage", "active_target_person", "user_name"):
            if isinstance(val, str) and val.strip():
                s = val.strip()
                if key == "active_target_person":
                    # 日記のフォルダ名（people/<相手>/）になるので、拡張機能から来た値でも外を指せない形にする
                    s = safe_person_dirname(s)[:NICKNAME_MAX]
                    if not s:
                        continue
                if state.get(key) != s:
                    state[key] = s
                    changed = True
        elif key == "hyperfocus_topics" and isinstance(val, list):
            topics = [str(x).strip() for x in val if str(x).strip()]
            if state.get("hyperfocus_topics") != topics:
                state["hyperfocus_topics"] = topics
                changed = True
        elif key == "candidate_topic_scores" and isinstance(val, dict):
            scores: dict[str, float] = {}
            for tk, tv in val.items():
                ts = str(tk).strip()
                if not ts:
                    continue
                try:
                    scores[ts] = round(float(tv), 2)
                except (TypeError, ValueError):
                    continue
            if state.get("candidate_topic_scores") != scores:
                state["candidate_topic_scores"] = scores
                changed = True
        elif key == "combat_focus":
            try:
                cf = round(clamp01(float(val)), 4)
            except (TypeError, ValueError):
                continue
            if state.get("combat_focus") != cf:
                state["combat_focus"] = cf
                changed = True
    if changed:
        save_state(char, state)
    return state


def state_as_text(state: dict[str, Any]) -> str:
    if not state:
        return "（状態値なし）"
    lines = []
    for k, v in state.items():
        if k in ("character_id", "character_name", "last_updated_iso", "event_cooldowns", "pending_event"):
            continue
        lines.append(f"- {k}: {v}")
    return "\n".join(lines)


def target_person(char: Character) -> str:
    return str(load_state(char).get("active_target_person") or "ユーザー")


# ---------------------------------------------------------------- Stage A → B（呼び方の切替） [F5]

UNLOCK_AFFECTION = 0.15
NICKNAME_MAX = 32


def clean_nickname(name: str) -> str:
    name = " ".join(str(name).split()).strip("「」『』\"' 　")
    for ch in "/\\:*?<>|":
        name = name.replace(ch, "")
    return name.strip(". ")[:NICKNAME_MAX]


# 対話モデルは propose/confirm_nickname を呼ばずに口だけで呼び方を変えがちなので、
# kernel がこの2つで当たったメッセージだけツールを必ず呼ばせる
_ASK_NICKNAME = re.compile(r"って呼んで|と呼んで|呼び方は|名前は\S+?(?:だよ|です|ね|。|$)")
_ANSWER_NICKNAME = re.compile(
    r"^\s*(?:うん|はい|いいよ|いい|おk|ok|おけ|オッケー|それで|そう|お願い|よろしく|いや|ううん|違う|ちがう|だめ|ダメ|やめ|やだ|no|yes)",
    re.IGNORECASE,
)


def looks_like_nickname_request(text: str) -> bool:
    return bool(_ASK_NICKNAME.search(text))


def looks_like_nickname_answer(text: str) -> bool:
    return bool(_ANSWER_NICKNAME.search(text))


def propose_nickname(char: Character, name: str) -> str:
    """呼び方の候補を覚える（まだ解禁しない）。"""
    name = clean_nickname(name)
    if not name:
        raise ValueError("呼び方が空")
    state = load_state(char)
    state["pending_nickname"] = name
    save_state(char, state)
    return name


def _add_private_person_route(char: Character, name: str) -> None:
    """people/<呼称>/ のファイルを PRIVATE_CORE の route に載せる（グループのしおり・全文検索・read_memory に出さない）。

    route の無いファイルは PUBLIC_SAFE 扱いになるので、個チャで作った相手のフォルダを ここで印付けする。
    routes が読めない・壊れている時は触らない（M624 は kernel 側で出る）。
    """
    path = char.routes_file
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {
            "schema_version": 1, "character_id": char.character_id, "routes": []}
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(data, dict) or not isinstance(data.get("routes", []), list):
        return
    routes = data.setdefault("routes", [])
    have = {str(r.get("file")) for r in routes if isinstance(r, dict)}
    changed = False
    for fname, label in (("profile.md", "プロフィール"), ("diary_log.md", "日記")):
        rel = f"long_term_memory/people/{name}/{fname}"
        if rel in have:
            continue
        routes.append({
            "id": f"person_{name}_{fname.split('.', 1)[0]}",
            "label": f"{name}（{label}・個チャ）",
            "category": "people",
            "scope": "PRIVATE_CORE",
            "file": rel,
            "keywords": [name],
            "fallback_mode": "tail",
            "description": f"個チャで「{name}」と呼ぶ相手の{label}（グループには出さない）",
        })
        changed = True
    if changed:
        try:
            _atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        except OSError:
            pass


def confirm_nickname(char: Character, accepted: bool) -> dict[str, Any]:
    """候補にユーザーが答えた。肯定なら解禁して people/<呼称>/ を作る。状態はここでだけ書き換える。"""
    state = load_state(char)
    name = state.pop("pending_nickname", None)
    if not name:
        raise ValueError("確認待ちの呼び方がない")
    if accepted:
        state["private_mode_unlocked"] = True
        state["active_target_person"] = name
        state["affection"] = clamp01(float(state.get("affection", 0.0)) + UNLOCK_AFFECTION)
        state["unlocked_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        person = char.root / "long_term_memory" / "people" / name
        person.mkdir(parents=True, exist_ok=True)
        profile = person / "profile.md"
        if not profile.exists():
            stamp = datetime.now().astimezone().strftime("%Y-%m-%d")
            profile.write_text(f"# {name}\n\n- {stamp}：「{name}」って呼んでいいって言ってくれた（個チャ解禁）。\n",
                               encoding="utf-8")
        _add_private_person_route(char, name)
    save_state(char, state)
    state["nickname"] = name
    return state


# ---------------------------------------------------------------- 第2層：フォーカス

def current_focus_path(char: Character) -> Path:
    return char.focus / "current_focus.md"


# 「これ覚えて」は ToxicPipes のクリップボード（focus_cache/clipboard.md）。蒸留で昇格して空に戻す。

def clipboard_entries(char: Character) -> list[str]:
    return ClipboardPipe(char_dir=char.root).read_recent_entries(limit=10_000)


def clear_clipboard(char: Character, entries: Optional[list[str]] = None) -> None:
    """entries を渡すと、その分（蒸留で読んだ分）だけ消す。蒸留中にピン留めされた分は残す。"""
    if entries is None:
        ClipboardPipe(char_dir=char.root).clear()
    else:
        ClipboardPipe(char_dir=char.root).remove_entries(entries)


# ---------------------------------------------------------------- 第3層：日記

def diary_path(char: Character, person: str) -> Path:
    # "C:" や ".." でキャラフォルダの外を指さないように（Windows で使えない文字も落とす）
    safe = safe_person_dirname(person) or "ユーザー"
    return char.root / "long_term_memory" / "people" / safe / "diary_log.md"


def append_diary(char: Character, person: str, room_id: str, body: str) -> Path:
    path = diary_path(char, person)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(f"# {char.display_name} の日記（{person}）\n", encoding="utf-8")
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"\n## {stamp}（{room_id}）\n\n{body.strip()}\n")
    return path
