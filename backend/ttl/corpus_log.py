"""ファインチューニング（SFT / DPO / RLHF）用の追記専用（Append-Only）月別 JSONL コーパスロガー。

保存先は `paths.runtime / "corpus" / <character_id> / "<YYYY-MM>.jsonl"`（ユーザーデータ配下の完全ローカル専用。
配布 ZIP や記憶同期 git には含めない）。

オプトイン仕様（既定 OFF）：
- `character.json` に `"corpus_log": {"enabled": true}` があるキャラ、または `settings.json` の
  `corpus_log.enabled` が true の時だけ記録する（キャラ側で明示的に `enabled: false` なら常に OFF）。

レコード種別（すべて末尾1行追記・過去行は一切書き換えない）：
1. `turn`     : キャラの発言完了時（`state_before`, `history_tail`, `user`, `meta`, `speech` 等）
2. `feedback` : 直後の `/pat`・`/hug`・`/clap`・`/heart`・`/poke` や `ext_event(touch)`（`reward` 付与）
3. `reject`   : `rewind_room`（取り消し・再生成）でボツになったキャラ発言（DPO 負例）
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

SCHEMA_VERSION = 1

DEFAULT_REWARDS: dict[str, float] = {
    "pat": 1.0,
    "hug": 1.0,
    "heart": 1.0,
    "clap": 1.0,
    "poke": 0.5,
    "tap": 0.5,
}

_PERSONA_HASH_CACHE: dict[str, tuple[tuple[tuple[str, int, int], ...], str]] = {}


def _now_iso(now: Optional[datetime] = None) -> tuple[datetime, str]:
    dt = now or datetime.now().astimezone()
    return dt, dt.isoformat(timespec="seconds")


def _merge_rewards(dst: dict[str, float], raw: Any) -> None:
    if not isinstance(raw, dict):
        return
    for k, v in raw.items():
        if isinstance(v, bool) or v is None:
            continue
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(fv):
            dst[str(k)] = fv


def config(char: Any, settings: Any = None) -> dict[str, Any]:
    """キャラ定義と settings から corpus_log 設定を解決する。"""
    base: dict[str, Any] = {
        "enabled": False,
        "history_tail_turns": 4,
        "include_group": True,
        "include_heartbeat": False,
        "rewards": dict(DEFAULT_REWARDS),
    }
    if settings is not None:
        scfg = settings.get("corpus_log", None)
        if isinstance(scfg, dict):
            for k in ("enabled", "history_tail_turns", "include_group", "include_heartbeat"):
                if k in scfg and scfg[k] is not None:
                    base[k] = scfg[k]
            _merge_rewards(base["rewards"], scfg.get("rewards"))
    ccfg = (getattr(char, "meta", None) or {}).get("corpus_log")
    if isinstance(ccfg, dict):
        for k in ("enabled", "history_tail_turns", "include_group", "include_heartbeat"):
            if k in ccfg and ccfg[k] is not None:
                base[k] = ccfg[k]
        _merge_rewards(base["rewards"], ccfg.get("rewards"))
    base["enabled"] = bool(base["enabled"])
    try:
        base["history_tail_turns"] = max(0, min(20, int(base["history_tail_turns"])))
    except (TypeError, ValueError):
        base["history_tail_turns"] = 4
    base["include_group"] = bool(base["include_group"])
    base["include_heartbeat"] = bool(base["include_heartbeat"])
    return base


def is_enabled(char: Any, settings: Any = None) -> bool:
    return bool(config(char, settings)["enabled"])


def persona_hash(char: Any) -> str:
    """00_AGENT/00_PERSONA_*.md の合算 SHA-256（先頭12桁）。学習時に版を識別するための指紋。"""
    try:
        files = list(char.persona_files())
    except Exception:
        return ""
    sig: list[tuple[str, int, int]] = []
    for p in files:
        try:
            st = p.stat()
            sig.append((p.name, st.st_mtime_ns, st.st_size))
        except OSError:
            continue
    key = str(getattr(char, "root", ""))
    sig_t = tuple(sig)
    cached = _PERSONA_HASH_CACHE.get(key)
    if cached and cached[0] == sig_t:
        return cached[1]
    h = hashlib.sha256()
    for p in files:
        try:
            h.update(p.name.encode("utf-8"))
            h.update(b"\0")
            h.update(p.read_bytes())
            h.update(b"\0")
        except OSError:
            continue
    digest = h.hexdigest()[:12] if sig else ""
    _PERSONA_HASH_CACHE[key] = (sig_t, digest)
    return digest


def month_path(corpus_root: Path, character_id: str, now: Optional[datetime] = None) -> Path:
    dt, _ = _now_iso(now)
    safe_id = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in str(character_id or "unknown"))
    return corpus_root / safe_id / f"{dt.strftime('%Y-%m')}.jsonl"


def append_record(corpus_root: Path, character_id: str, record: dict[str, Any], *,
                  now: Optional[datetime] = None) -> Optional[Path]:
    """1レコードを月別 JSONL の末尾へ追記する。IO 失敗時は会話を止めず None を返す。"""
    path = month_path(corpus_root, character_id, now=now)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        return path
    except OSError:
        return None


def build_history_tail(recent_msgs: list[dict[str, Any]], character_id: str, max_turns: int) -> list[dict[str, Any]]:
    """直近の会話から学習用の軽量履歴（末尾 max_turns*2 件）を作る。"""
    if max_turns <= 0 or not recent_msgs:
        return []
    out: list[dict[str, Any]] = []
    for m in recent_msgs:
        kind = str(m.get("kind") or "")
        if kind not in ("user", "char", "action"):
            continue
        text = str(m.get("text") or "").strip()
        if not text:
            continue
        speaker = str(m.get("speaker") or "")
        out.append({
            "role": "assistant" if (kind == "char" and speaker == character_id) else "user",
            "kind": kind,
            "speaker": speaker,
            "name": str(m.get("name") or speaker),
            "text": text,
        })
    return out[-(max_turns * 2):]


def compact_state_before(state: dict[str, Any]) -> dict[str, Any]:
    """state_before を学習に要る主要キーだけへ整理する。"""
    out: dict[str, Any] = {
        "mode": str(state.get("current_mode") or ""),
    }
    for k in ("affection", "combat_focus", "anxiety", "boredom", "curiosity_wait"):
        if k in state and state[k] is not None:
            try:
                out[k] = round(float(state[k]), 4)
            except (TypeError, ValueError):
                pass
    if "_elapsed_min" in state and state["_elapsed_min"] is not None:
        try:
            out["elapsed_min"] = round(float(state["_elapsed_min"]), 2)
        except (TypeError, ValueError):
            pass
    return out


def find_recent_char_turn_id(room_history: list[dict[str, Any]], character_id: str) -> Optional[str]:
    """直前のキャラ返答の turn_id を返す。途中に通常の user 発言が入っていれば None。"""
    for m in reversed(room_history):
        kind = str(m.get("kind") or "")
        if kind == "char" and m.get("speaker") == character_id:
            tid = str(m.get("turn_id") or "").strip()
            return tid or None
        if kind == "user":
            return None
        # action（/pat の連打等）は跨いで直前の返答に紐づける
    return None


def record_turn(
    corpus_root: Path,
    char: Any,
    settings: Any,
    *,
    turn_id: str,
    room_id: str,
    room_kind: str,
    scope: str,
    model_kind: str,
    model: str,
    state_before: dict[str, Any],
    recent_msgs: list[dict[str, Any]],
    user_text: str,
    user_kind: str,
    meta: Optional[dict[str, Any]],
    speech: str,
    final_mode: str,
    final_voice: Optional[dict[str, Any]],
    used_tools: list[str],
    thoughts: str = "",
    is_heartbeat: bool = False,
    interrupted: bool = False,
    now: Optional[datetime] = None,
) -> Optional[Path]:
    """1ターンの完了結果を Append-Only コーパスへ記録する。"""
    cfg = config(char, settings)
    if not cfg["enabled"]:
        return None
    if room_kind == "group" and not cfg["include_group"]:
        return None
    if is_heartbeat and not cfg["include_heartbeat"]:
        return None
    if not (speech or "").strip() and not interrupted:
        return None
    dt, ts = _now_iso(now)
    rec: dict[str, Any] = {
        "v": SCHEMA_VERSION,
        "type": "turn",
        "turn_id": turn_id,
        "ts": ts,
        "character_id": char.character_id,
        "room_id": room_id,
        "room_kind": room_kind,
        "scope": scope,
        "model_kind": model_kind,
        "model": model,
        "is_heartbeat": bool(is_heartbeat),
        "interrupted": bool(interrupted),
        "persona_hash": persona_hash(char),
        "state_before": compact_state_before(state_before),
        "history_tail": build_history_tail(recent_msgs, char.character_id, cfg["history_tail_turns"]),
        "user": user_text,
        "user_kind": user_kind,
        "meta": dict(meta) if isinstance(meta, dict) else None,
        "speech": speech,
        "final_mode": final_mode,
        "final_voice": dict(final_voice) if isinstance(final_voice, dict) else None,
        "used_tools": list(used_tools),
    }
    if thoughts:
        rec["thoughts"] = thoughts
    return append_record(corpus_root, char.character_id, rec, now=dt)


def record_feedback(
    corpus_root: Path,
    char: Any,
    settings: Any,
    *,
    room_id: str,
    room_kind: str = "",
    target_turn_id: Optional[str],
    kind: str,
    source: str,
    reward: Optional[float] = None,
    detail: str = "",
    now: Optional[datetime] = None,
) -> Optional[Path]:
    """直前ターンへの正のフィードバック（/pat・/hug・touch 等）を追記する。"""
    cfg = config(char, settings)
    if not cfg["enabled"] or not target_turn_id:
        return None
    if room_kind == "group" and not cfg["include_group"]:
        return None
    val = float(reward) if reward is not None else float(cfg["rewards"].get(kind, 1.0))
    dt, ts = _now_iso(now)
    rec: dict[str, Any] = {
        "v": SCHEMA_VERSION,
        "type": "feedback",
        "ts": ts,
        "character_id": char.character_id,
        "room_id": room_id,
        "target_turn_id": target_turn_id,
        "kind": kind,
        "source": source,
        "reward": round(val, 4),
    }
    if detail:
        rec["detail"] = detail
    return append_record(corpus_root, char.character_id, rec, now=dt)


def record_reject(
    corpus_root: Path,
    char: Any,
    settings: Any,
    *,
    room_id: str,
    room_kind: str = "",
    target_turn_id: Optional[str],
    reason: str,
    rejected_speech: str = "",
    now: Optional[datetime] = None,
) -> Optional[Path]:
    """取り消し・再生成（rewind_room）でボツになったターンを DPO 負例として追記する。"""
    cfg = config(char, settings)
    if not cfg["enabled"] or not target_turn_id:
        return None
    if room_kind == "group" and not cfg["include_group"]:
        return None
    dt, ts = _now_iso(now)
    rec: dict[str, Any] = {
        "v": SCHEMA_VERSION,
        "type": "reject",
        "ts": ts,
        "character_id": char.character_id,
        "room_id": room_id,
        "target_turn_id": target_turn_id,
        "reason": reason,
        "rejected_speech": rejected_speech,
    }
    return append_record(corpus_root, char.character_id, rec, now=dt)


# ------------------------------------------------------------------ 学習前コンパイラ（SFT / DPO 結合）


def _iter_jsonl_files(sources: Path | Iterable[Path]) -> list[Path]:
    if isinstance(sources, Path):
        if sources.is_dir():
            return sorted(sources.glob("*.jsonl"))
        return [sources] if sources.is_file() else []
    out: list[Path] = []
    for p in sources:
        if p.is_dir():
            out.extend(sorted(p.glob("*.jsonl")))
        elif p.is_file():
            out.append(p)
    return out


def compile_dataset(sources: Path | Iterable[Path]) -> dict[str, Any]:
    """Append-Only の月別 JSONL 群から、SFT レコードと DPO ペア（chosen vs rejected）を結合して返す。"""
    turns: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    feedbacks: dict[str, list[dict[str, Any]]] = {}
    rejects: dict[str, dict[str, Any]] = {}

    for path in _iter_jsonl_files(sources):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            rtype = rec.get("type")
            if rtype == "turn" and rec.get("turn_id"):
                tid = str(rec["turn_id"])
                turns.append(rec)
                by_id[tid] = rec
            elif rtype == "feedback" and rec.get("target_turn_id"):
                feedbacks.setdefault(str(rec["target_turn_id"]), []).append(rec)
            elif rtype == "reject" and rec.get("target_turn_id"):
                rejects[str(rec["target_turn_id"])] = rec

    sft: list[dict[str, Any]] = []
    accepted_by_char_room: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for idx, t in enumerate(turns):
        tid = str(t["turn_id"])
        fbs = feedbacks.get(tid, [])
        reward = round(sum(float(f.get("reward") or 0.0) for f in fbs), 4)
        fb_kinds = [str(f.get("kind") or "") for f in fbs if f.get("kind")]
        if tid in rejects or t.get("interrupted") or not str(t.get("speech") or "").strip():
            continue
        item = {
            **t,
            "reward": reward,
            "feedback_kinds": fb_kinds,
            "_order": idx,
        }
        sft.append(item)
        cr_key = (str(t.get("character_id") or ""), str(t.get("room_id") or ""))
        accepted_by_char_room.setdefault(cr_key, []).append(item)

    # DPO ペア：regenerate でボツになった完了済みターンと、同じ (character_id, room_id) で
    # 直後に採用された同一 user 入力の再生成ターンだけを対にする（undo や interrupted 断片、別キャラは除外）
    dpo: list[dict[str, Any]] = []
    for idx, t in enumerate(turns):
        tid = str(t["turn_id"])
        rej = rejects.get(tid)
        if rej is None:
            continue
        if rej.get("reason") != "regenerate":
            continue
        if t.get("interrupted") or not str(t.get("speech") or "").strip():
            continue
        cr_key = (str(t.get("character_id") or ""), str(t.get("room_id") or ""))
        next_accepted = next((c for c in accepted_by_char_room.get(cr_key, []) if c["_order"] > idx), None)
        if next_accepted is None:
            continue
        if str(next_accepted.get("user") or "") != str(t.get("user") or ""):
            continue
        chosen = next_accepted
        dpo.append({
            "character_id": t.get("character_id"),
            "room_id": t.get("room_id"),
            "scope": chosen.get("scope"),
            "user": t.get("user"),
            "history_tail": chosen.get("history_tail"),
            "state_before": chosen.get("state_before"),
            "chosen_turn_id": chosen.get("turn_id"),
            "chosen_meta": chosen.get("meta"),
            "chosen_speech": chosen.get("speech"),
            "chosen_reward": chosen.get("reward", 0.0),
            "rejected_turn_id": tid,
            "rejected_meta": t.get("meta"),
            "rejected_speech": t.get("speech"),
            "reject_reason": rej.get("reason"),
        })

    for item in sft:
        item.pop("_order", None)

    return {
        "sft": sft,
        "dpo": dpo,
        "stats": {
            "total_turns": len(turns),
            "sft_count": len(sft),
            "rejected_count": len(rejects),
            "dpo_pairs": len(dpo),
            "positive_reward_turns": sum(1 for x in sft if float(x.get("reward") or 0.0) > 0),
        },
    }
