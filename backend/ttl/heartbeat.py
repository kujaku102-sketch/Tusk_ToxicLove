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

import json
import math
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

PING_TAG = "[HEARTBEAT_PING]"

DEFAULT_RULE: dict[str, Any] = {
    "enabled": True,           # 新しいキャラは ON（2026-11-19 文豪の決定）。character.json の heartbeat.enabled で切る
    "preset": "normal",        # 性格の土台（PRESETS）。数値はこの上に character.json の値を重ねる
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

# 性格の土台。キャラは preset を選んで、違うところだけ数値や directives で上書きする
PRESETS: dict[str, dict[str, Any]] = {
    "clingy": {  # 甘えん坊：早く寂しくなって、よく鳴く
        "minutes_to_max": 60, "min_idle_min": 10, "min_gap_min": 10, "max_pings": 4, "anxiety_per_hour": 0.15,
        "directives": {
            "4": "ずっと放置（{n}回目、これで最後）。寂しさを隠さず甘えて、戻ってきたら構ってと約束させて静かにする。",
        },
    },
    "normal": {},
    "shy": {  # 控えめ：なかなか鳴かない、2回まで
        "minutes_to_max": 240, "min_idle_min": 45, "min_gap_min": 30, "max_pings": 2,
        "directives": {
            "1": "{target}から{idle}何もない。邪魔にならないよう、遠慮がちに短く声をかけて。",
            "2": "まだ返事がない（{n}回目、これで最後）。気にしてないふりをして、待ってると一言だけ。",
        },
    },
    "quiet": {  # 静か：放置1回につき1回だけ、押し付けない
        "minutes_to_max": 480, "min_idle_min": 90, "min_gap_min": 60, "max_pings": 1,
        "directives": {
            "1": "{target}から{idle}何もない。作業の区切りを気づかうように、返事を求めず短く一言だけ声をかけて。",
        },
    },
}


def rule_for(meta: dict[str, Any], force_enabled: bool = False,
             template_meta: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """既定値 → preset → character.json の heartbeat の順に重ねる。directives は段階ごとに上書き。

    ユーザーデータのキャラに heartbeat が無い時は、配布テンプレートの heartbeat を使う
    （既に入っているキャラはテンプレートの変更がコピーされないため）。
    settings の heartbeat.characters に入っているキャラは、character.json で enabled を書いていなければ ON。
    """
    own = meta.get("heartbeat")
    if own is None and template_meta:
        own = template_meta.get("heartbeat")
    own = own or {}
    preset_name = str(own.get("preset") or DEFAULT_RULE["preset"])
    preset = PRESETS.get(preset_name, {})
    rule = {**DEFAULT_RULE, **{k: v for k, v in preset.items() if k != "directives"},
            **{k: v for k, v in own.items() if k != "directives"}}
    rule["preset"] = preset_name if preset_name in PRESETS else "normal"
    rule["directives"] = {**DEFAULT_RULE["directives"], **(preset.get("directives") or {}),
                          **(own.get("directives") or {})}
    if force_enabled and "enabled" not in own:
        rule["enabled"] = True
    return rule


def write_setting(char_root: Path, template_meta: Optional[dict[str, Any]], *, enabled: Optional[bool] = None,
                  preset: Optional[str] = None) -> dict[str, Any]:
    """character.json の heartbeat に ON/OFF と性格を書く。数値の上書きはそのまま残す。書いた後の meta を返す。

    ユーザーデータ側に heartbeat が無ければ、テンプレートのルールを写してから変える。
    """
    if preset is not None and preset not in PRESETS:
        raise ValueError(f"preset は {' / '.join(PRESETS)} のどれか")
    f = char_root / "character.json"
    meta = json.loads(f.read_text(encoding="utf-8"))
    own = meta.get("heartbeat")
    if own is None:
        own = dict((template_meta or {}).get("heartbeat") or {})
    if enabled is not None:
        own["enabled"] = bool(enabled)
    if preset is not None:
        own["preset"] = preset
    meta["heartbeat"] = own
    f.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return meta


def template_meta(templates: Path, char_id: str) -> Optional[dict[str, Any]]:
    f = templates / char_id / "character.json"
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None
    except (OSError, ValueError):
        return None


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
