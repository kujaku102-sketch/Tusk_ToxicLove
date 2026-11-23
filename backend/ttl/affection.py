"""好感度（affection）の段階：段階ごとの距離感と、話すたびの少しずつの上がり方。

2026-11-19 文豪の指示（いろはのペルソナ改定）：最初は「ただのぷるり区民」と話す低い好感度から始めて、
affection が上がるにつれて口調・甘さを解禁する。キャラごとの差は character.json に数値と文章で書く（コードは持たない）。

全キャラ共通の仕組み（2026-11-19 文豪の指示で、いろは専用から広げた）。character.json の書き方::

    "affection": {
      "enabled": true,                 ON/OFF（書かなければ、levels を持つキャラは ON・持たないキャラは OFF）
      "initial": 0.12,                 初期値（キャラを作った時・初めて ON にした時・refresh --reset-affection）
      "levels": [                      段階。min が閾値
        {"min": 0.0,  "label": "Lv.1 初期", "tone": "…", "mode": "…",
         "heartbeat_directives": {"1": "…"}, "heartbeat_anxiety_directives": {"quiet_cling": "…"}},
        {"min": 0.30, "label": "Lv.2 顔馴染み", "tone": "…"},
        {"min": 0.65, "label": "Lv.3 沼", "tone": "…"}
      ],
      "growth": {"per_message": 0.01, "per_day_max": 0.05},   上がり方（話しかけるたび／1日の上限）
      "cheats": {"合言葉": 0.75}                              裏コード
    },
    "greetings": {"first_chat": "…"}

* tone は毎ターン、発言の前に短く添える（セッションの文脈はキャッシュされて古くなるため）。
* mode（任意）はその段階の基本の話し方モード。好感度が段階をまたいだら current_mode もそれに替わる。
* heartbeat_* は Heartbeat の指示をその段階だけ上書きする（heartbeat.evaluate）。
* greetings.first_chat は、そのルームで最初のひとことの時だけ添える（チャット初回の定型あいさつ）。
* OFF のキャラは何も変わらない（距離感も添えない・上がりもしない・裏コードも効かない）。
* ON で levels が無いキャラは、控えめな共通の段階（DEFAULT_LEVELS）を使う。作り直さなくていい。
* 前の版の書き方（トップの affection_levels / affection_growth / affection_cheats）もそのまま読む。
* ユーザー側の character.json に無い項目は、配布テンプレートのものを使う（Heartbeat と同じ）。
"""

from __future__ import annotations

import re
import time
from typing import Any, Optional

DEFAULT_GROWTH = {"per_message": 0.01, "per_day_max": 0.0}
DEFAULT_INITIAL = 0.3

# ON にしたけど段階を書いていないキャラの、控えめな共通の段階。キャラの性格はペルソナのまま、距離の近さだけ動かす
DEFAULT_LEVELS = [
    {"min": 0.0, "label": "Lv.1 はじめまして",
     "tone": "まだ知り合って間もない。いつもの性格のまま、少しだけ距離を置いて、なれなれしくしない。"},
    {"min": 0.35, "label": "Lv.2 話し慣れてきた",
     "tone": "話し慣れてきた。いつもの性格のまま肩の力を抜いて、軽い冗談や相手の話の拾い直しを少し足してよい。"},
    {"min": 0.7, "label": "Lv.3 気心の知れた仲",
     "tone": "気心の知れた仲。いつもの性格のまま、くだけた言い方や相手を気づかうひとことを自然に足してよい。"},
]

# 前の版（PR 17）の書き方：トップに置いた key → affection ブロックの中の名前
LEGACY_KEYS = {"levels": "affection_levels", "growth": "affection_growth", "cheats": "affection_cheats"}


def pick(name: str, *metas: Optional[dict[str, Any]]) -> Any:
    """ユーザー側 → テンプレートの順に、affection ブロック → 前の版のトップの key を見る。無ければ None。"""
    for m in metas:
        if not m:
            continue
        block = m.get("affection")
        if isinstance(block, dict) and block.get(name) is not None:
            return block[name]
        legacy = LEGACY_KEYS.get(name)
        if legacy and m.get(legacy) is not None:
            return m[legacy]
    return None


def _sorted_levels(raw: Any) -> list[dict[str, Any]]:
    out = [dict(lv) for lv in (raw or []) if isinstance(lv, dict)]
    return sorted(out, key=lambda lv: float(lv.get("min", 0.0)))


def enabled(meta: dict[str, Any], template_meta: Optional[dict[str, Any]] = None) -> bool:
    """好感度の段階を使うか。enabled を書いていなければ、段階を書いてあるキャラだけ ON（前の版と同じ）。"""
    on = pick("enabled", meta, template_meta)
    if on is not None:
        return bool(on)
    return bool(pick("levels", meta, template_meta))


def initial(meta: dict[str, Any], template_meta: Optional[dict[str, Any]] = None) -> float:
    v = pick("initial", meta, template_meta)
    try:
        return max(0.0, min(1.0, float(v)))
    except (TypeError, ValueError):
        return DEFAULT_INITIAL


def levels(meta: dict[str, Any], template_meta: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
    """段階を min の小さい順に返す。OFF なら空。ON で書いていなければ共通の段階。"""
    if not enabled(meta, template_meta):
        return []
    return _sorted_levels(pick("levels", meta, template_meta)) or _sorted_levels(DEFAULT_LEVELS)


def level_for(lvls: list[dict[str, Any]], affection: float) -> Optional[dict[str, Any]]:
    """affection が入る段階（min 以上で一番上のもの）。"""
    cur = None
    for lv in lvls:
        if affection >= float(lv.get("min", 0.0)):
            cur = lv
    return cur or (lvls[0] if lvls else None)


def growth_rule(meta: dict[str, Any], template_meta: Optional[dict[str, Any]] = None) -> dict[str, float]:
    raw = pick("growth", meta, template_meta)
    return {**DEFAULT_GROWTH, **{k: float(v) for k, v in (raw or {}).items() if k in DEFAULT_GROWTH}}


def grow(state: dict[str, Any], rule: dict[str, float], now: Optional[float] = None) -> float:
    """ユーザーが話しかけるたびに per_message だけ上げる。per_day_max > 0 の時だけ日次上限を掛け、0 以下は無制限（0.0〜1.0）。"""
    day = time.strftime("%Y-%m-%d", time.localtime(now or time.time()))
    if state.get("affection_day") != day:
        state["affection_day"] = day
        state["affection_day_gain"] = 0.0
    cap = float(rule.get("per_day_max") or 0.0)
    per_msg = max(0.0, float(rule.get("per_message") or 0.0))
    if cap > 0.0:
        room = max(0.0, cap - float(state.get("affection_day_gain") or 0.0))
        step = min(per_msg, room)
    else:
        step = per_msg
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


# ---------------------------------------------------------------- 裏コード（2026-11-19 文豪の指示）
# 段階を最短で確かめるための隠しコマンド。画面やヘルプには出さない。
#   合言葉：character.json の affection.cheats（いろはは「いろはだけのせんせー」で 0.75、2026-11-19 文豪の決定）
#   CUI：ttl char affection <キャラ> [値]      チャット：/affection [キャラ] <値>（「/好感度」でも可）
#   値：0〜1 の数 / lv1・lv2・lv3（その段階の入口）/ max（1.0）/ +0.1・-0.1（いまから足し引き）

CHEAT_RE = re.compile(r"^\s*/(?:affection|好感度)(?:\s+(.*))?$", re.IGNORECASE)


def cheats(meta: dict[str, Any], template_meta: Optional[dict[str, Any]] = None) -> dict[str, float]:
    """合言葉 → 好感度（character.json の affection.cheats）。チャットにそのまま打つと、その値になる。OFF なら空。"""
    if not enabled(meta, template_meta):
        return {}
    raw = pick("cheats", meta, template_meta)
    out = {}
    for k, v in (raw or {}).items():
        try:
            out[str(k).strip()] = float(v)
        except (TypeError, ValueError):
            continue
    return out


def parse_cheat(text: str) -> Optional[list[str]]:
    """チャットの裏コードなら引数（空白区切り）を返す。違えば None。"""
    m = CHEAT_RE.match(text or "")
    return None if m is None else (m.group(1) or "").split()


def parse_value(raw: str, lvls: list[dict[str, Any]], current: float) -> float:
    v = raw.strip().lower()
    if v == "max":
        return 1.0
    if v.startswith("lv") and v[2:].isdigit():
        n = int(v[2:])
        if not 1 <= n <= len(lvls):
            raise ValueError(f"lv1〜lv{len(lvls)}")
        return float(lvls[n - 1].get("min", 0.0))
    try:
        num = float(v)
    except ValueError:
        raise ValueError("0〜1 の数か lv1〜lv3 / max / +0.1") from None
    if v[0] in "+-":
        num = current + num
    return max(0.0, min(1.0, num))


def set_affection(state: dict[str, Any], lvls: list[dict[str, Any]], raw: str) -> dict[str, Any]:
    """affection を直接書き換えて、段階の基本モードにも合わせる。前後を返す。"""
    before = float(state.get("affection") or 0.0)
    after = round(parse_value(raw, lvls, before), 4)
    state["affection"] = after
    follow_mode(state, lvls)
    lv = level_for(lvls, after) or {}
    return {"before": before, "after": after, "level": lv.get("label", ""), "mode": state.get("current_mode")}



# ---------------------------------------------------------------- ON/OFF（キャラの一覧のボタン・ttl char affection <キャラ> on|off）

def write_enabled(char_root: Any, template_meta: Optional[dict[str, Any]], on: bool) -> dict[str, Any]:
    """character.json の affection.enabled を書く。段階や上がり方はそのまま残す。書いた後の meta を返す。"""
    import json
    from pathlib import Path

    p = Path(char_root) / "character.json"
    meta = json.loads(p.read_text(encoding="utf-8"))
    block = meta.get("affection") if isinstance(meta.get("affection"), dict) else {}
    meta["affection"] = {**block, "enabled": bool(on)}
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)
    return meta


def start(state: dict[str, Any], meta: dict[str, Any], template_meta: Optional[dict[str, Any]] = None) -> bool:
    """ON のキャラで好感度を使い始める時（ON にした時・ON で最初に話しかけられた時）に呼ぶ。

    初めて（state に affection_since が無い）なら印を付け、次のどちらかなら affection を初期値（affection.initial）にする。
    直したら True。
    * 段階を書いていないキャラ：Claude のように前から affection 0.5 が置いてあるだけなので、初期値から始め直す。
    * state.json に affection がまだ無い（ttl char new や雛形 zip から作ったばかり）。
    前の版から段階つきで育っているキャラ（いろは）は、印を付けるだけで値は触らない。
    """
    if "affection_since" in state:
        return False
    state["affection_since"] = time.strftime("%Y-%m-%d")
    if pick("levels", meta, template_meta) and "affection" in state:
        return False
    state["affection"] = initial(meta, template_meta)
    for k in ("affection_day", "affection_day_gain"):
        state.pop(k, None)
    return True
