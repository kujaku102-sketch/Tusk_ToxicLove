"""3層記憶の読み書き（docs/spec/04_memory.md）。

状態の書き換えはモデルに任せず、必ずここ（カーネルのコード）で行う。
"""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .characters import Character

BUFFER_MARK = "## バッファログ（未蒸留）"
STATE_RANGE_KEYS = ("boredom", "affection", "combat_focus", "curiosity_wait", "anxiety")


def room_key(room_id: str) -> str:
    """ルームIDから手元メモのファイル名を作る。dm:<id> → dm、それ以外 → room_<id>。"""
    if room_id.startswith("dm:"):
        return "dm"
    return "room_" + room_id.replace(":", "_").replace("/", "_")


def clamp01(v: float) -> float:
    return max(0.0, min(1.0, float(v)))


# ---------------------------------------------------------------- 第1層：手元メモ

def scratchpad_path(char: Character, room_id: str) -> Path:
    return char.sessions_dir / f"{room_key(room_id)}.md"


def scratchpad_template(char: Character, room_id: str) -> str:
    state = load_state(char)
    return (
        f"# {char.display_name} 手元メモ（{room_id}）\n\n"
        "> 毎ターン追記され、蒸留したら長期記憶へ移して空に戻る。\n\n"
        "## セッションメタデータ\n"
        f"- room_id: \"{room_id}\"\n"
        f"- target_person: \"{state.get('active_target_person', '')}\"\n"
        f"- private_mode_unlocked: {str(bool(state.get('private_mode_unlocked', False))).lower()}\n"
        f"- started_at: \"{datetime.now().astimezone().isoformat(timespec='seconds')}\"\n\n"
        f"{BUFFER_MARK}\n"
    )


def ensure_scratchpad(char: Character, room_id: str) -> Path:
    path = scratchpad_path(char, room_id)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(scratchpad_template(char, room_id), encoding="utf-8")
    return path


def read_scratchpad(char: Character, room_id: str) -> str:
    return ensure_scratchpad(char, room_id).read_text(encoding="utf-8")


def scratchpad_buffer(char: Character, room_id: str) -> str:
    """未蒸留分だけ返す。"""
    text = read_scratchpad(char, room_id)
    if BUFFER_MARK in text:
        text = text.split(BUFFER_MARK, 1)[1]
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("<!--")]
    return "\n".join(lines).strip()


def append_turn(char: Character, room_id: str, heard: str, said: str, *, interrupted: bool = False) -> None:
    """毎ターン、要点を追記する [D1]。heard はそのキャラが受け取った内容、said は本人の発言。"""
    path = ensure_scratchpad(char, room_id)
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    heard = _squash(heard, 400)
    said = _squash(said, 400) + ("（途中で止まった）" if interrupted else "")
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"- [{stamp}] 聞いた: {heard}\n  言った: {said}\n")


def reset_scratchpad(char: Character, room_id: str) -> None:
    scratchpad_path(char, room_id).write_text(scratchpad_template(char, room_id), encoding="utf-8")


def all_room_ids_with_buffer(char: Character) -> list[str]:
    out = []
    if not char.sessions_dir.is_dir():
        return out
    for p in sorted(char.sessions_dir.glob("*.md")):
        text = p.read_text(encoding="utf-8")
        rid = _room_id_from_scratchpad(text) or ("dm:" + char.character_id if p.stem == "dm" else p.stem)
        if scratchpad_buffer(char, rid):
            out.append(rid)
    return out


def _room_id_from_scratchpad(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("- room_id:"):
            return line.split(":", 1)[1].strip().strip('"')
    return ""


def _squash(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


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
    state["last_updated_iso"] = datetime.now().astimezone().isoformat(timespec="seconds")
    tmp = char.state_file.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(char.state_file)


def on_user_input(char: Character) -> dict[str, Any]:
    """相手から入力があった瞬間に boredom / curiosity_wait を 0 に（state_simulation_rule §3）。"""
    state = load_state(char)
    state["boredom"] = 0.0
    state["curiosity_wait"] = 0.0
    state["last_chat_time"] = int(time.time())
    save_state(char, state)
    return state


def set_mode(char: Character, mode: str) -> None:
    state = load_state(char)
    if state.get("current_mode") != mode:
        state["current_mode"] = mode
        save_state(char, state)


def state_as_text(state: dict[str, Any]) -> str:
    if not state:
        return "（状態値なし）"
    lines = []
    for k, v in state.items():
        if k in ("character_id", "character_name", "last_updated_iso"):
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


def propose_nickname(char: Character, name: str) -> str:
    """呼び方の候補を覚える（まだ解禁しない）。"""
    name = clean_nickname(name)
    if not name:
        raise ValueError("呼び方が空")
    state = load_state(char)
    state["pending_nickname"] = name
    save_state(char, state)
    return name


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
    save_state(char, state)
    state["nickname"] = name
    return state


# ---------------------------------------------------------------- 第2層：フォーカス

def current_focus_path(char: Character) -> Path:
    return char.focus / "current_focus.md"


def remember(char: Character, text: str) -> None:
    """「これ覚えて」を current_focus.md に即時記録する（remember Tool）。"""
    path = current_focus_path(char)
    body = path.read_text(encoding="utf-8") if path.exists() else "# 現在のフォーカス\n"
    head = "## 覚えておくこと（remember）"
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d")
    entry = f"- [{stamp}] {_squash(text, 500)}\n"
    if head in body:
        body = body.replace(head + "\n", head + "\n" + entry, 1)
    else:
        body = body.rstrip() + f"\n\n{head}\n{entry}"
    path.write_text(body, encoding="utf-8")


# ---------------------------------------------------------------- 第3層：日記

def diary_path(char: Character, person: str) -> Path:
    safe = person.replace("/", "_").replace("\\", "_").strip() or "ユーザー"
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
