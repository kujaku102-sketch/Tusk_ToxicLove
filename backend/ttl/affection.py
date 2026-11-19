"""好感度（affection）の段階：段階ごとの距離感と、話すたびの少しずつの上がり方。

2026-11-19 文豪の指示（いろはのペルソナ改定）：最初は「ただのぷるり区民」と話す低い好感度から始めて、
affection が上がるにつれて口調・甘さを解禁する。キャラごとの差は character.json に数値と文章で書く（コードは持たない）。

character.json の書き方::

    "affection_levels": [
      {"min": 0.0,  "label": "Lv.1 初期", "tone": "…",
       "heartbeat_directives": {"1": "…"}, "heartbeat_anxiety_directives": {"quiet_cling": "…"}},
      {"min": 0.30, "label": "Lv.2 顔馴染み", "tone": "…"},
      {"min": 0.65, "label": "Lv.3 沼", "tone": "…"}
    ],
    "affection_growth": {"per_message": 0.01, "per_day_max": 0.05},
    "greetings": {"first_chat": "…"}

* tone は毎ターン、発言の前に短く添える（セッションの文脈はキャッシュされて古くなるため）。
* mode（任意）はその段階の基本の話し方モード。好感度が段階をまたいだら current_mode もそれに替わる。
* heartbeat_* は Heartbeat の指示をその段階だけ上書きする（heartbeat.evaluate）。
* greetings.first_chat は、そのルームで最初のひとことの時だけ添える（チャット初回の定型あいさつ）。
* affection_levels を持たないキャラは何も変わらない（上がりもしない）。
* ユーザー側の character.json に無ければ、配布テンプレートのものを使う（Heartbeat と同じ）。
"""

from __future__ import annotations

import time
from typing import Any, Optional

DEFAULT_GROWTH = {"per_message": 0.01, "per_day_max": 0.05}


def levels(meta: dict[str, Any], template_meta: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
    """段階を min の小さい順に返す。無ければ空。"""
    raw = meta.get("affection_levels")
    if raw is None and template_meta:
        raw = template_meta.get("affection_levels")
    out = [dict(lv) for lv in (raw or []) if isinstance(lv, dict)]
    return sorted(out, key=lambda lv: float(lv.get("min", 0.0)))


def level_for(lvls: list[dict[str, Any]], affection: float) -> Optional[dict[str, Any]]:
    """affection が入る段階（min 以上で一番上のもの）。"""
    cur = None
    for lv in lvls:
        if affection >= float(lv.get("min", 0.0)):
            cur = lv
    return cur or (lvls[0] if lvls else None)


def growth_rule(meta: dict[str, Any], template_meta: Optional[dict[str, Any]] = None) -> dict[str, float]:
    raw = meta.get("affection_growth")
    if raw is None and template_meta:
        raw = template_meta.get("affection_growth")
    return {**DEFAULT_GROWTH, **{k: float(v) for k, v in (raw or {}).items() if k in DEFAULT_GROWTH}}


def grow(state: dict[str, Any], rule: dict[str, float], now: Optional[float] = None) -> float:
    """ユーザーが話しかけるたびに per_message だけ上げる。1日に上がるのは per_day_max まで。上がった量を返す。"""
    day = time.strftime("%Y-%m-%d", time.localtime(now or time.time()))
    if state.get("affection_day") != day:
        state["affection_day"] = day
        state["affection_day_gain"] = 0.0
    room = max(0.0, float(rule["per_day_max"]) - float(state.get("affection_day_gain") or 0.0))
    step = min(float(rule["per_message"]), room)
    if step <= 0:
        return 0.0
    cur = float(state.get("affection") or 0.0)
    new = min(1.0, cur + step)
    state["affection"] = round(new, 4)
    state["affection_day_gain"] = round(float(state.get("affection_day_gain") or 0.0) + (new - cur), 4)
    return new - cur


def follow_mode(state: dict[str, Any], lvls: list[dict[str, Any]]) -> None:
    """段階に mode があれば、いまの current_mode が「どれかの段階の mode」の時だけ今の段階のものへ合わせる。

    ゲームのキレ芸や不安のモードなど、段階と関係ないモードの最中は触らない（声の感情 VoiceEmotion4 は mode から出る）。
    """
    lv = level_for(lvls, float(state.get("affection") or 0.0))
    want = (lv or {}).get("mode")
    if not want:
        return
    base_modes = {x.get("mode") for x in lvls if x.get("mode")}
    if state.get("current_mode") in base_modes or not state.get("current_mode"):
        state["current_mode"] = want


def first_greeting(meta: dict[str, Any], template_meta: Optional[dict[str, Any]] = None) -> str:
    g = meta.get("greetings")
    if g is None and template_meta:
        g = template_meta.get("greetings")
    return str((g or {}).get("first_chat") or "")


def turn_note(meta: dict[str, Any], state: dict[str, Any],
              template_meta: Optional[dict[str, Any]] = None, *, first: bool = False) -> str:
    """毎ターン発言の前に添える、いまの距離感の一言。段階が無いキャラは空。

    first=True（このルームでまだ誰も話していない）で greetings.first_chat があれば、それを言うように添える。
    """
    out = []
    lv = level_for(levels(meta, template_meta), float(state.get("affection") or 0.0))
    if lv and lv.get("tone"):
        out.append(f"[いまの距離感：{lv.get('label', '')}。{lv['tone']}（数値や段階名は口に出さない）]")
    greet = first_greeting(meta, template_meta) if first else ""
    if greet:
        out.append(f"[このルームで最初のひとこと：ほかの話は足さずに「{greet}」とだけ言う]")
    return "\n".join(out)
