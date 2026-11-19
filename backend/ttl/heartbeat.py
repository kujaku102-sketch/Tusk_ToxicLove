"""Heartbeat：放っておかれたキャラが自分から話しかける判定（たすこの追加設計メモ §2）。

Nanakiba-Tasko の tasko_heartbeat.py（退屈度の確率ダイス＋連投 ping）を TTL 向けに詰め直したもの。

* カーネルは時計だけ持ち、Tick ごとに有効なキャラへ `evaluate()` を配る。ここは純粋な計算で、API は叩かない（0円）。
* 発火（fire=True）した時だけ、カーネルが個チャへ `[HEARTBEAT_PING]` を投げて1回話してもらう。
* キャラごとの差は character.json の `heartbeat` に数値で書く（コードは持たせない）。無ければ DEFAULT_RULE。

たすこ版から変えたところ：

1. Tick の長さに確率が引きずられない。たすこ版は「10分ごとに boredom% のダイス」なので、
   Tick を1分にすると10倍鳴く。ここでは「10分あたり boredom の確率」を Tick の長さで割り戻す。
2. 放置直後は鳴かない（min_idle_min）。連投は max_pings 回で止めて、返事が来るまで黙る。
3. ping の間隔の下限（min_gap_min）。連投しても前の ping から最低これだけ空ける。
4. 「おやすみ」の後も黙らない（2026-11-19 文豪の決定）。蒸留で全メモが切れても、放置時間で普通に鳴く。
5. 発火時のセリフはサンプルを選ばず、段階ごとの指示だけ渡す（言い回しはキャラの文脈に任せる）。
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Any, Optional

PING_TAG = "[HEARTBEAT_PING]"

DEFAULT_RULE: dict[str, Any] = {
    "enabled": False,          # キャラごとに ON にする（settings の heartbeat.characters でも ON にできる）
    "minutes_to_max": 120,     # 最後の入力からこの分数で boredom が 1.0
    "per_minutes": 10,         # boredom がそのまま「この分数あたりの発火確率」になる
    "min_idle_min": 20,        # 放置がこれより短いうちは鳴かない
    "min_gap_min": 15,         # 自分の前の ping から最低これだけ空ける
    "max_pings": 3,            # 返事が無いまま連投するのはここまで
    "anxiety_per_hour": 0.0,   # 放置1時間あたりの anxiety の増え方（0 で増やさない。たすこは 0.15）
    "anxiety_cap": 0.6,
    "directives": {
        "1": "{target}から{idle}返事がない。直前の話や今の作業に触れて、自分から軽く話しかけて。",
        "2": "まだ返事がない（{n}回目）。少し拗ねたり甘えたりして、もう一度だけ声をかけて。",
        "3": "ずっと返事がない（{n}回目）。これで最後。無理に返事を求めず、待ってると伝えて静かにする。",
    },
}


def rule_for(meta: dict[str, Any], force_enabled: bool = False) -> dict[str, Any]:
    """character.json の heartbeat を既定値に重ねる。directives は段階ごとに上書き。"""
    own = meta.get("heartbeat") or {}
    rule = {**DEFAULT_RULE, **{k: v for k, v in own.items() if k != "directives"}}
    rule["directives"] = {**DEFAULT_RULE["directives"], **(own.get("directives") or {})}
    if force_enabled and "enabled" not in own:
        rule["enabled"] = True
    return rule


@dataclass
class Verdict:
    fire: bool
    reason: str            # fire / off / idle_short / gap / max_pings / dice
    prob: float = 0.0      # この Tick での発火確率
    ping: int = 0          # 発火したら何回目か
    directive: str = ""


def _idle_text(sec: float) -> str:
    m = int(sec // 60)
    return f"{m // 60}時間{m % 60}分" if m >= 60 else f"{m}分"


def evaluate(rule: dict[str, Any], state: dict[str, Any], now: float, dt: float,
             rng: Optional[random.Random] = None, target: str = "") -> Verdict:
    """state.json の中身を更新し、発火するかを返す。state はその場で書き換える（保存は呼び出し側）。

    dt は前の Tick からの秒数。確率はこれで割り戻すので、Tick を何秒にしても鳴く頻度は変わらない。
    """
    rng = rng or random
    last = float(state.get("last_chat_time") or 0)
    idle = max(0.0, now - last) if last else 0.0
    idle_min = idle / 60.0

    boredom = min(1.0, idle_min / max(1e-6, float(rule["minutes_to_max"]))) if last else 0.0
    state["boredom"] = round(boredom, 3)
    # curiosity_wait：30分までは 0.1 まで、その後は半日で 0.95 に寄っていく（たすこと同じ曲線）
    cw = min(0.1, idle / 18000.0) if idle < 1800 else min(0.95, idle / 43200.0)
    state["curiosity_wait"] = round(cw, 3)
    per_hour = float(rule.get("anxiety_per_hour") or 0)
    if per_hour > 0:
        ambient = min(float(rule.get("anxiety_cap", 0.6)), idle_min / 60.0 * per_hour)
        state["anxiety"] = round(max(float(state.get("anxiety") or 0), ambient), 3)

    if not rule.get("enabled"):
        return Verdict(False, "off")
    if not last or idle_min < float(rule["min_idle_min"]):
        return Verdict(False, "idle_short")
    pings = int(state.get("consecutive_pings") or 0)
    if pings >= int(rule["max_pings"]):
        return Verdict(False, "max_pings")
    last_ping = float(state.get("last_ping_time") or 0)
    if last_ping and now - last_ping < float(rule["min_gap_min"]) * 60:
        return Verdict(False, "gap")

    anxiety = float(state.get("anxiety") or 0)
    rate = max(boredom, anxiety if anxiety >= 0.30 else 0.0)  # per_minutes 分あたりの確率
    window = max(1.0, float(rule["per_minutes"]) * 60)
    prob = 1.0 - math.pow(1.0 - min(rate, 0.999999), max(0.0, dt) / window) if rate > 0 else 0.0
    if rng.random() >= prob:
        return Verdict(False, "dice", prob=prob)

    n = pings + 1
    dirs = rule["directives"]
    template = dirs.get(str(n)) or dirs.get(str(max(int(k) for k in dirs if str(k).isdigit())), "")
    directive = template.format(target=target or "相手", idle=_idle_text(idle), n=n)
    return Verdict(True, "fire", prob=prob, ping=n, directive=directive)


def mark_fired(state: dict[str, Any], verdict: Verdict, now: float) -> None:
    state["consecutive_pings"] = verdict.ping
    state["last_ping_time"] = int(now)


def reset_on_input(state: dict[str, Any]) -> None:
    """ユーザーから入力があった：連投を戻す（boredom などは memory.on_user_input が戻す）。"""
    state["consecutive_pings"] = 0
    state.pop("last_ping_time", None)


def ping_text(verdict: Verdict) -> str:
    return f"{PING_TAG}（ユーザーの発言ではない。{verdict.directive}）"
