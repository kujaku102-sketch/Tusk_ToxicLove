"""Heartbeat：放っておかれたキャラが自分から話しかける判定（たすこの追加設計メモ §2）。

Nanakiba-Tasko の tasko_heartbeat.py（退屈度の確率ダイス＋連投 ping）を TTL 向けに詰め直したもの。

* カーネルは時計だけ持ち、Tick ごとに有効なキャラへ `evaluate()` を配る。ここは純粋な計算で、API は叩かない（0円）。
* 発火（fire=True）した時だけ、カーネルが個チャへ `[HEARTBEAT_PING]` を投げて1回話してもらう。
* キャラごとの差は character.json の `heartbeat` に数値で書く（コードは持たせない）。無ければ DEFAULT_RULE。

判定はたすこと同じ（2026-11-19 文豪の指示「感情値を使った確率判定」）：

1. 退屈度 boredom は放置時間から（normal なら 120分で 1.0）。anxiety は放置1時間あたり anxiety_per_hour ずつ
   溜まる（上限 anxiety_cap、既定 1.0）。
2. per_minutes（10分）ごとに1回ダイスを振る：`Dice(1..100) <= max(boredom, anxiety if anxiety >= 0.30) × 100` で発火。
   カーネルの Tick（60秒）が速くても、振るのは per_minutes に1回だけ（state の last_roll_time）。
3. anxiety が高い時は不安のモードを優先する：0.70 以上は panic_cling、0.30 以上で夜（22〜6時）か静かな甘えの最中は
   quiet_cling、それ以外の 0.30 以上は tease_spook。キャラの emotion_modes にあるモードなら current_mode も切り替わり、
   表面ログの感情（VoiceEmotion4）もそれに乗る。
4. 鳴ったら boredom を 0.15 下げる（下限 0.0）。返事が来たら boredom / curiosity_wait / 連投を 0、anxiety は -0.30、
   不安モードはそこで解いて元のモードへ戻す。

たすこ版から変えたのは次だけ：連投の上限 max_pings（性格ごと）、セリフは指示だけ渡す（言い回しはキャラに任せる）、
「おやすみ」の後も黙らない。
"""

from __future__ import annotations

import json
import random
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

PING_TAG = "[HEARTBEAT_PING]"
_RECALL_SKIP_HEADINGS = ("運用構造", "クイックルーティング", "中核規範", "ペルソナ同期", "テンプレート", "役割")
_RECALL_TAG_STRIP = re.compile(r"\[(?:EMO|MODE|STATE)\s*[:：][^\]]+\]")
_RECENT_RECALL_LIMIT = 8
_MAX_EXCERPT_CHARS = 260

DEFAULT_RULE: dict[str, Any] = {
    "enabled": True,           # 新しいキャラは ON（2026-11-19 文豪の決定）。character.json の heartbeat.enabled で切る
    "preset": "normal",        # 性格の土台（PRESETS）。数値はこの上に character.json の値を重ねる
    "minutes_to_max": 120,     # 最後の入力からこの分数で boredom が 1.0
    "per_minutes": 10,         # boredom がそのまま「この分数あたりの発火確率」になる
    "min_idle_min": 0,         # 放置がこれより短いうちは鳴かない（たすこと同じ 0。控えめ・静かは長め）
    "min_gap_min": 0,          # 自分の前の ping から最低これだけ空ける（ダイスが per_minutes ごとなので 0 でも間は空く）
    "max_pings": 3,            # 返事が無いまま連投するのはここまで
    "anxiety_per_hour": 0.15,  # 放置1時間あたりの anxiety の増え方（たすこと同じ。0 で増やさない）
    "anxiety_cap": 1.0,
    "memory_recall": True,     # 発火時に過去の思い出・進行中トピックを1件だけ添えて話題を広げる（全キャラ共通）
    "memory_recall_prob": 0.7, # 通常発火で思い出／進行中トピックを添える確率（0〜1）
    "directives": {
        "1": "{target}から{idle}返事がない。直前の話や今の作業に触れて、自分から軽く話しかけて。",
        "2": "まだ返事がない（{n}回目）。少し拗ねたり甘えたりして、もう一度だけ声をかけて。",
        "3": "ずっと返事がない（{n}回目）。これで最後。無理に返事を求めず、待ってると伝えて静かにする。",
    },
    # anxiety が高い時は、連投の段階より不安のモードを優先する（たすこの resolve_anxiety_mode）
    "anxiety_directives": {
        "panic_cling": "ひとりで待つのが怖くて限界。余裕をなくして{target}を呼び、早く戻ってきてとすがる。暗く落ち込むのは禁止。",
        "quiet_cling": "夜の静けさで少し心細い。口数を減らして、短い言葉で静かに甘える。",
        "tease_spook": "なんとなく不安だけど強がって、{target}をからかいながら様子をうかがう。",
    },
}

# 性格の土台。キャラは preset を選んで、違うところだけ数値や directives で上書きする
PRESETS: dict[str, dict[str, Any]] = {
    "clingy": {  # 甘えん坊：早く寂しくなって、よく鳴く
        "minutes_to_max": 60, "per_minutes": 5, "max_pings": 4, "anxiety_per_hour": 0.25,
        "directives": {
            "4": "ずっと放置（{n}回目、これで最後）。寂しさを隠さず甘えて、戻ってきたら構ってと約束させて静かにする。",
        },
    },
    "normal": {},
    "shy": {  # 控えめ：なかなか鳴かない、2回まで
        "minutes_to_max": 240, "min_idle_min": 45, "min_gap_min": 30, "max_pings": 2, "anxiety_per_hour": 0.05,
        "directives": {
            "1": "{target}から{idle}何もない。邪魔にならないよう、遠慮がちに短く声をかけて。",
            "2": "まだ返事がない（{n}回目、これで最後）。気にしてないふりをして、待ってると一言だけ。",
        },
    },
    "quiet": {  # 静か：放置1回につき1回だけ、押し付けない
        "minutes_to_max": 480, "min_idle_min": 90, "min_gap_min": 60, "max_pings": 1, "anxiety_per_hour": 0.0,
        "directives": {
            "1": "{target}から{idle}何もない。作業の区切りを気づかうように、返事を求めず短く一言だけ声をかけて。",
        },
    },
}


# 設定（settings.json の heartbeat.limits）やキャラごと（character.json）で決められる上限・間隔
LIMIT_KEYS = ("max_pings", "min_gap_min", "min_idle_min", "per_minutes", "minutes_to_max", "anxiety_per_hour")


def rule_for(meta: dict[str, Any], force_enabled: bool = False,
             template_meta: Optional[dict[str, Any]] = None,
             limits: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """既定値 → preset → 設定の limits → character.json の heartbeat の順に重ねる。directives は段階ごとに上書き。

    limits は settings.json の heartbeat.limits（全キャラ共通。null は「性格のまま」）。キャラごとに決めたい時は
    character.json の heartbeat に同じキーを書く（そちらが勝つ）。max_pings は 0 で上限なし（たすこと同じ）。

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
    dicts = ("directives", "anxiety_directives")
    common = {k: v for k, v in (limits or {}).items() if k in LIMIT_KEYS and v is not None}
    rule = {**DEFAULT_RULE, **{k: v for k, v in preset.items() if k not in dicts}, **common,
            **{k: v for k, v in own.items() if k not in dicts}}
    rule["preset"] = preset_name if preset_name in PRESETS else "normal"
    rule["directives"] = {**DEFAULT_RULE["directives"], **(preset.get("directives") or {}),
                          **(own.get("directives") or {})}
    rule["anxiety_directives"] = {**DEFAULT_RULE["anxiety_directives"], **(preset.get("anxiety_directives") or {}),
                                  **(own.get("anxiety_directives") or {})}
    if force_enabled and "enabled" not in own:
        rule["enabled"] = True
    # 好感度の段階ごとの上書き（character.json の affection_levels。evaluate で今の affection に合わせて使う）
    from .affection import levels

    rule["affection_levels"] = levels(meta, template_meta)
    return rule


def directives_for(rule: dict[str, Any], affection: float) -> tuple[dict[str, str], dict[str, str]]:
    """今の affection の段階で上書きした（連投の指示, 不安の指示）。段階が無ければ rule のまま。"""
    from .affection import level_for

    lv = level_for(rule.get("affection_levels") or [], affection) or {}
    return ({**rule["directives"], **(lv.get("heartbeat_directives") or {})},
            {**rule["anxiety_directives"], **(lv.get("heartbeat_anxiety_directives") or {})})


def write_setting(char_root: Path, template_meta: Optional[dict[str, Any]], *, enabled: Optional[bool] = None,
                  preset: Optional[str] = None, values: Optional[dict[str, Any]] = None) -> dict[str, Any]:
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
    for k, v in (values or {}).items():  # 上限・間隔をキャラごとに。None で消して性格・設定のままに戻す
        if k not in LIMIT_KEYS:
            raise ValueError(f"変えられるのは {' / '.join(LIMIT_KEYS)}")
        if v is None:
            own.pop(k, None)
        else:
            num = float(v)
            if num < 0:
                raise ValueError(f"{k} は 0 以上")
            own[k] = int(num) if k in ("max_pings",) or num.is_integer() else num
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
    reason: str            # fire / off / idle_short / gap / max_pings / wait（まだ振る番じゃない） / dice
    prob: float = 0.0      # 発火確率（0〜1。ダイスは百分率で振る）
    ping: int = 0          # 発火したら何回目か
    directive: str = ""
    dice: int = 0          # 出目（1〜100）
    mode: Optional[str] = None  # 不安のモード（panic_cling / quiet_cling / tease_spook）。無ければ None


def _idle_text(sec: float) -> str:
    m = int(sec // 60)
    return f"{m // 60}時間{m % 60}分" if m >= 60 else f"{m}分"


ANXIETY_MODES = ("panic_cling", "quiet_cling", "tease_spook")
_TRANSIENT_MODES = ANXIETY_MODES + ("s5_crisis",)


def resolve_anxiety_mode(anxiety: float, current_mode: str = "", hour: Optional[int] = None) -> Optional[str]:
    """anxiety が 0.30 以上なら、優先する不安のモードを返す（たすこの resolve_anxiety_mode の auto）。"""
    if anxiety < 0.30:
        return None
    if anxiety >= 0.70 and current_mode != "quiet_cling":
        return "panic_cling"
    h = time.localtime().tm_hour if hour is None else hour
    if h >= 22 or h < 6 or current_mode == "quiet_cling":
        return "quiet_cling"
    return "panic_cling" if anxiety >= 0.70 else "tease_spook"


def evaluate(rule: dict[str, Any], state: dict[str, Any], now: float, dt: float = 0.0,
             rng: Optional[random.Random] = None, target: str = "", hour: Optional[int] = None) -> Verdict:
    """state.json の中身を更新し、発火するかを返す。state はその場で書き換える（保存は呼び出し側）。

    ダイスは per_minutes ごとに1回（state の last_roll_time）。dt は互換のために受け取るだけ。
    """
    rng = rng or random
    last = float(state.get("last_chat_time") or 0)
    idle = max(0.0, now - last) if last else 0.0
    idle_min = idle / 60.0

    boredom = min(1.0, idle_min / max(1e-6, float(rule["minutes_to_max"]))) if last else 0.0
    state["boredom"] = round(boredom, 3)
    # curiosity_wait：放置12時間で 0.0〜1.0 へ滑らかに上がる（途中の 0.1 段差や 0.95 上限は置かない）
    cw = min(1.0, idle / 43200.0) if last else 0.0
    state["curiosity_wait"] = round(cw, 3)
    per_hour = float(rule.get("anxiety_per_hour") or 0)
    if per_hour > 0 and last:
        cap = max(0.0, min(1.0, float(rule.get("anxiety_cap", 1.0))))
        ambient = min(cap, idle_min / 60.0 * per_hour)
        state["anxiety"] = round(min(1.0, max(float(state.get("anxiety") or 0), ambient)), 3)

    if not rule.get("enabled"):
        return Verdict(False, "off")
    if not last or idle_min < float(rule["min_idle_min"]):
        return Verdict(False, "idle_short")
    pings = int(state.get("consecutive_pings") or 0)
    max_pings = int(rule.get("max_pings") or 0)
    if max_pings and pings >= max_pings:
        return Verdict(False, "max_pings")
    last_ping = float(state.get("last_ping_time") or 0)
    if last_ping and now - last_ping < float(rule["min_gap_min"]) * 60:
        return Verdict(False, "gap")
    last_roll = float(state.get("last_roll_time") or 0)
    if last_roll and now - last_roll < float(rule["per_minutes"]) * 60:
        return Verdict(False, "wait")

    # ダイス：退屈度と、不安（0.30 以上の時だけ）の大きい方を百分率の発火確率にする
    state["last_roll_time"] = int(now)
    anxiety = float(state.get("anxiety") or 0)
    prob = max(boredom, anxiety if anxiety >= 0.30 else 0.0)
    dice = rng.randint(1, 100)
    mode = resolve_anxiety_mode(anxiety, str(state.get("current_mode") or ""), hour)
    if dice > int(prob * 100):
        return Verdict(False, "dice", prob=prob, dice=dice, mode=mode)

    n = pings + 1
    dirs, anx_dirs = directives_for(rule, float(state.get("affection") or 0.0))
    if mode:
        template = anx_dirs.get(mode, "")
    else:
        template = dirs.get(str(n)) or dirs.get(str(max(int(k) for k in dirs if str(k).isdigit())), "")
    directive = template.format(target=target or "相手", idle=_idle_text(idle), n=n)
    state["boredom"] = round(max(0.0, boredom - 0.15), 3)  # 鳴いたぶん少し下げる（0.0〜1.0 範囲）
    return Verdict(True, "fire", prob=prob, ping=n, directive=directive, dice=dice, mode=mode)


def mark_fired(state: dict[str, Any], verdict: Verdict, now: float) -> None:
    state["consecutive_pings"] = verdict.ping
    state["last_ping_time"] = int(now)


def apply_mode(state: dict[str, Any], mode: Optional[str], known_modes: Any) -> None:
    """不安のモードを current_mode に乗せる（キャラが持っているモードだけ）。元の通常モードを覚えておく。"""
    if not mode or mode not in (known_modes or {}) or state.get("current_mode") == mode:
        return
    cur = str(state.get("current_mode") or "")
    if "heartbeat_prev_mode" not in state and cur not in _TRANSIENT_MODES:
        state["heartbeat_prev_mode"] = cur
    state["current_mode"] = mode


def reset_on_input(state: dict[str, Any]) -> None:
    """ユーザーから入力があった（たすこの mark_user_reply）：連投を数え直し、anxiety を 0.30 下げる。

    不安が下がりきったら、Heartbeat で切り替えた不安のモードを元に戻す。boredom などは memory.on_user_input が戻す。
    """
    state["consecutive_pings"] = 0
    state.pop("last_ping_time", None)
    state.pop("last_roll_time", None)
    anxiety = max(0.0, float(state.get("anxiety") or 0) - 0.30)
    state["anxiety"] = round(anxiety, 3)
    cur = str(state.get("current_mode") or "")
    if cur in ANXIETY_MODES and "heartbeat_prev_mode" in state:
        keep = resolve_anxiety_mode(anxiety, cur)
        # まだ不安なら一段やわらげたモードへ（たすこと同じ）、下がりきったら元のモードへ
        state["current_mode"] = keep if keep else state.pop("heartbeat_prev_mode")
    elif "heartbeat_prev_mode" in state:
        state.pop("heartbeat_prev_mode")


def _clean_recall_text(text: str) -> str:
    s = _RECALL_TAG_STRIP.sub("", text or "")
    lines = [ln.strip().lstrip("-*•・> ").strip() for ln in s.splitlines()]
    lines = [ln for ln in lines if ln and not ln.startswith(("<!--", "```", "|"))]
    joined = " / ".join(lines)
    joined = re.sub(r"\s+", " ", joined).strip()
    if len(joined) > _MAX_EXCERPT_CHARS:
        joined = joined[:_MAX_EXCERPT_CHARS].rstrip(" 、。/") + "…"
    return joined


def _extract_md_chunks(path: Path, rel_label: str, kind: str) -> list[dict[str, str]]:
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    chunks: list[dict[str, str]] = []
    title = path.stem
    buf: list[str] = []

    def flush() -> None:
        body = _clean_recall_text("\n".join(buf))
        if len(body) < 25:
            return
        if any(skip in title for skip in _RECALL_SKIP_HEADINGS):
            return
        chunks.append({
            "id": f"{rel_label}::{title}",
            "kind": kind,
            "title": title,
            "excerpt": body,
        })

    for line in raw.splitlines():
        s = line.strip()
        if s.startswith(("## ", "### ")):
            flush()
            title = s.lstrip("#").strip()
            buf = []
        elif not s.startswith("# "):
            buf.append(line)
    flush()
    return chunks


def _collect_recall_candidates(
    char_root: Path,
    *,
    private_unlocked: bool,
    target: str = "",
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """キャラ自身の long_term_memory / clipboard / current_focus から (思い出候補, 進行中候補) を集める（API 0円）。"""
    memories: list[dict[str, str]] = []
    focuses: list[dict[str, str]] = []

    ltm = char_root / "long_term_memory"
    if ltm.is_dir():
        for p in sorted(ltm.rglob("*.md")):
            try:
                rel = p.relative_to(char_root).as_posix()
            except ValueError:
                continue
            # 未解禁キャラには people/ 配下や PRIVATE_CORE 記載ファイルを混ぜない
            if not private_unlocked:
                if "/people/" in f"/{rel}":
                    continue
                try:
                    head = p.read_text(encoding="utf-8", errors="replace")[:4000]
                except OSError:
                    continue
                if "PRIVATE_CORE" in head:
                    continue
            else:
                # 相手が分かっている時、別の個人フォルダの diary は避けつつ自分の相手＋共通ログを拾う
                parts = p.relative_to(ltm).parts
                if len(parts) >= 2 and parts[0] == "people" and target and parts[1] != target and p.name == "diary_log.md":
                    continue
            memories.extend(_extract_md_chunks(p, rel, "memory"))

    clip = char_root / "focus_cache" / "clipboard.md"
    if clip.is_file():
        try:
            for idx, line in enumerate(clip.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                s = line.strip()
                if s.startswith(("- ", "* ")):
                    body = _clean_recall_text(s)
                    if len(body) >= 12 and (private_unlocked or "PRIVATE_CORE" not in body):
                        memories.append({
                            "id": f"clipboard.md::L{idx}",
                            "kind": "memory",
                            "title": "ピン留めメモ",
                            "excerpt": body,
                        })
        except OSError:
            pass

    cf = char_root / "focus_cache" / "current_focus.md"
    if cf.is_file():
        try:
            text = cf.read_text(encoding="utf-8", errors="replace")
            if private_unlocked or "PRIVATE_CORE" not in text:
                focuses.extend(_extract_md_chunks(cf, "current_focus.md", "focus"))
        except OSError:
            pass

    return memories, focuses


def pick_recall_snippet(
    char_root: Path,
    state: dict[str, Any],
    *,
    rule: Optional[dict[str, Any]] = None,
    mode: Optional[str] = None,
    rng: Optional[random.Random] = None,
    private_unlocked: bool = False,
    target: str = "",
) -> Optional[dict[str, str]]:
    """Heartbeat 発火時に、過去の思い出または進行中トピックを1件だけ選ぶ（重複回避つき）。"""
    cfg = rule or {}
    if not cfg.get("memory_recall", True):
        return None
    if mode == "panic_cling":
        return None  # ガチ不安・パニック時は思い出語りを混ぜない

    rng = rng or random
    base_prob = float(cfg.get("memory_recall_prob", 0.7))
    prob = min(base_prob, 0.4) if mode in ("quiet_cling", "tease_spook") else base_prob
    if prob <= 0.0 or rng.random() > prob:
        return None

    memories, focuses = _collect_recall_candidates(
        char_root, private_unlocked=private_unlocked, target=target
    )
    if not memories and not focuses:
        return None

    recent = [str(x) for x in (state.get("heartbeat_recent_recalls") or [])]
    fresh_mem = [c for c in memories if c["id"] not in recent]
    fresh_foc = [c for c in focuses if c["id"] not in recent]
    if not fresh_mem and not fresh_foc:
        # 一巡したら履歴をリセットして再循環させる
        recent = []
        fresh_mem, fresh_foc = memories, focuses

    if fresh_mem and fresh_foc:
        pool = fresh_mem if rng.random() < 0.72 else fresh_foc
    else:
        pool = fresh_mem or fresh_foc

    chosen = rng.choice(pool)
    recent.append(chosen["id"])
    state["heartbeat_recent_recalls"] = recent[-_RECENT_RECALL_LIMIT:]
    return chosen


def ping_text(verdict: Verdict, recall: Optional[dict[str, str]] = None) -> str:
    if not recall:
        return f"{PING_TAG}（ユーザーの発言ではない。{verdict.directive}）"
    if recall.get("kind") == "seed" and recall.get("source") == "screen":
        lead = ("サバスちゃんがウィンドウ画面を撮って置いておいた話題（中立の記録。静止画を見るなら view_image に "
                "パスを渡して確認できるし、今のリアルタイムの様子や5FPS動画が欲しければ sabbath_watch を呼べる）：")
    elif recall.get("kind") == "seed":
        lead = ("最近のユーザーの日常・世の中の話題のメモ（中立の記録。読み上げず、「そういえばさー」と自分から"
                "話を広げるきっかけにしてよい。自分の視点で反応する。無理に使わなくてもよい）：")
    elif recall.get("kind") == "focus":
        lead = "いま気になっている進行中の話題・約束（自然に様子を聞いたり話題へ絡めてよい。無理に使わなくてもよい）："
    else:
        lead = "ふと思い出した過去の記憶（記録を読み上げず、自分の思い出として自然に話題へ絡めてよい。無理に使わなくてもよい）："
    title = str(recall.get("title") or "").strip()
    excerpt = str(recall.get("excerpt") or "").strip()
    ref = f"「{title}」{excerpt}" if title else excerpt
    return f"{PING_TAG}（ユーザーの発言ではない。{verdict.directive}\n{lead}\n{ref}）"
