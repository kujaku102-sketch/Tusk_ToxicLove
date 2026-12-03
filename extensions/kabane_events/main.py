"""百目鬼かばね イベント機構＆動的「興味対象5選」バースト制御（TTL モジュール型拡張機能）。

CHAR_KABANE_SPEC.md に基づき、以下をかばね専用モジュール内に閉じる：
1. 0.20 突破：先客への気づき＆「センパイ」移行イベント（apology_senpai）
2. 0.30 突破：Phase 1 名前呼びイベント ➔ 「◯◯くん」移行（phase1_ask_name）
3. 裏観察による候補トピックスコア収集（candidate_topic_scores）
4. 0.50 突破：Phase 2 早口長文許可イベント ➔ YES で上位5選（hyperfocus_topics）確定
5. 好物5選ヒット時の早口長文バースト（hyperfocus_burst）＆呼び捨て定着（yobisute_transition）
6. バースト直後の次ターンクールダウン照れ（burst_cooldown_blush）
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Optional

EXT_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = EXT_DIR / "config.json"

_YES_RE = re.compile(
    r"(いいよ|いいぞ|いいぜ|どうぞ|話して|聞いて|聞かせて|引かない|ひかない|おk|ok|おけ|オッケー|オッケ"
    r"|(?<![ぁ-んァ-ヶー])(?:うん|はい)(?![ぁ-んァ-ヶー])"
    r"|構わない|かまわない|大丈夫|だいじょうぶ|もち|もちろん|yes\b|sure\b)",
    re.IGNORECASE,
)
_NO_RE = re.compile(
    r"(だめ|ダメ|いや|やだ|やめ|無理|むり|うんざり|めんど|面倒|あとで|後で|今は|静かに|いいや|no\b|nope)",
    re.IGNORECASE,
)
_URGENT_WORK_RE = re.compile(
    r"(エラー|traceback|スタックトレース|バグ|修正して|実装して|ビルド|pytest|git |diff|コード見て)",
    re.IGNORECASE,
)
_NAME_EXTRACT_PATTERNS = (
    re.compile(r"(?:名前は|俺は|僕は|私は|わたしは)\s*([一-龥ぁ-んァ-ヶーA-Za-z0-9_]{1,16}?)(?:って呼んで|と呼んで|って呼べば|と呼べば|でいいよ|でいい|だよ|です|かな|$)"),
    re.compile(r"([一-龥ぁ-んァ-ヶーA-Za-z0-9_]{1,16}?)(?:って呼んで|と呼んで|って呼べば|と呼べば|でいいよ|でいい|だよ|です|かな)"),
)
_BARE_NAME_RE = re.compile(r"^[一-龥ぁ-んァ-ヶーA-Za-z0-9_]{1,12}$")

# 会話・作業ファイルから裏で拾うトピック抽出用（英単語・カタカナ語・漢字語）
_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_+-]{2,20}|[ァ-ヶー]{3,16}|[一-龥]{2,8}")
_STOP_WORDS = {
    "これ", "それ", "あれ", "ここ", "そこ", "どこ", "なに", "なん", "今日", "昨日", "明日",
    "自分", "時間", "作業", "確認", "変更", "修正", "実装", "追加", "削除", "作成", "設定",
    "問題", "対応", "実行", "結果", "場合", "必要", "可能", "状態", "現在", "最初", "最後",
    "テスト", "ファイル", "フォルダ", "コード", "エラー", "チャット", "メッセージ",
    "the", "and", "for", "with", "that", "this", "from", "have", "are", "was", "not", "true", "false",
    "none", "null", "return", "import", "class", "def", "const", "let", "var", "function",
    "かばね", "センパイ", "キミ", "たすこ", "いろは",
}


def _load_config(path: Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "apology_senpai_enabled": True,
        "apology_senpai_min_affection": 0.20,
        "ask_name_enabled": True,
        "ask_name_min_affection": 0.30,
        "ask_name_retry_cooldown_sec": 3600,
        "burst_permission_enabled": True,
        "burst_permission_min_affection": 0.50,
        "burst_permission_min_topics": 3,
        "burst_permission_retry_cooldown_sec": 3600,
        "height_lookup_enabled": True,
        "height_lookup_min_affection": 0.65,
        "unwritten_page_enabled": True,
        "unwritten_page_min_affection": 0.80,
        "hyperfocus_count": 5,
        "default_fallback_topics": [
            "シューゲイザー",
            "プログレッシブロック",
            "分厚い本",
            "深夜の作業環境",
            "デバッグ",
        ],
        "topic_min_len": 2,
        "topic_max_candidates": 40,
    }
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            defaults.update(loaded)
    except (OSError, json.JSONDecodeError):
        pass
    return defaults


def _joined_user_text(msgs: list[Any]) -> str:
    parts: list[str] = []
    for m in msgs or []:
        if isinstance(m, dict):
            t = str(m.get("text") or m.get("content") or "").strip()
        else:
            t = str(m or "").strip()
        if t:
            parts.append(t)
    return "\n".join(parts)


def _extract_user_name(text: str) -> Optional[str]:
    cleaned = text.strip().strip("「」『』\"'。、！!？?")
    if not cleaned:
        return None
    for pat in _NAME_EXTRACT_PATTERNS:
        m = pat.search(cleaned)
        if m:
            cand = m.group(1).strip()
            if cand and cand not in ("キミ", "センパイ", "先輩", "名前", "私", "俺", "僕"):
                return cand
    if _BARE_NAME_RE.match(cleaned) and cleaned not in ("うん", "はい", "いいよ", "だめ", "いや"):
        return cleaned
    return None


def _extract_topic_candidates(text: str, touched_files: list[str], min_len: int = 2) -> list[str]:
    found: list[str] = []
    for tok in _TOKEN_RE.findall(text or ""):
        low = tok.lower()
        if len(tok) < min_len or low in _STOP_WORDS or tok in _STOP_WORDS:
            continue
        found.append(tok)
    for fpath in touched_files or []:
        stem = Path(str(fpath)).stem
        if stem and len(stem) >= min_len and stem.lower() not in _STOP_WORDS:
            found.append(stem)
    return found


def _default_events_completed(state: dict[str, Any]) -> dict[str, bool]:
    base = {
        "intro_oki_mono": True,
        "apology_senpai": False,
        "phase1_ask_name": False,
        "phase2_burst_permission": False,
        "yobisute_transition": False,
        "phase3_height_lookup": False,
        "phase4_unwritten_page": False,
    }
    raw = state.get("events_completed")
    if isinstance(raw, dict):
        for k in base:
            if k in raw:
                base[k] = bool(raw[k])
    for cid in (state.get("events_cleared") or []):
        s = str(cid).strip()
        if s in base:
            base[s] = True
    return base


def _count_confident_topics(scores: dict[str, Any]) -> int:
    return sum(
        1 for k, v in (scores or {}).items() if str(k).strip() and float(v or 0.0) > 0.0
    )


def _select_top_topics(
    scores: dict[str, Any],
    fallbacks: list[str],
    count: int = 5,
) -> list[str]:
    ranked = sorted(
        ((str(k), float(v)) for k, v in (scores or {}).items() if str(k).strip() and float(v) > 0),
        key=lambda kv: (-kv[1], kv[0]),
    )
    selected: list[str] = [k for k, _ in ranked[:count]]
    for fb in fallbacks:
        if len(selected) >= count:
            break
        if fb not in selected:
            selected.append(fb)
    return selected[:count]


class KabaneEventsExtension:
    """百目鬼かばね イベント＆動的興味5選コントローラ。"""

    def __init__(
        self,
        *,
        config_path: Path = DEFAULT_CONFIG_PATH,
        now_fn: Callable[[], float] = time.time,
    ):
        self.config_path = config_path
        self.now_fn = now_fn

    def _cfg(self) -> dict[str, Any]:
        return _load_config(self.config_path)

    # ---------------------------------------------------------------- before turn

    def on_before_turn(self, ctx: dict[str, Any]) -> dict[str, Any]:
        if ctx.get("speaker") != "domeki_kabane":
            return {}
        cfg = self._cfg()
        state = dict(ctx.get("state") or {})
        room_kind = str(ctx.get("room_kind") or "private")
        is_hb = bool(ctx.get("is_heartbeat"))
        user_text = _joined_user_text(list(ctx.get("user_messages") or []))
        affection = float(state.get("affection") or 0.0)
        completed = _default_events_completed(state)
        cleared = set(state.get("events_cleared") or [])
        cooldowns = dict(state.get("event_cooldowns") or {})
        pending = dict(state["pending_event"]) if isinstance(state.get("pending_event"), dict) else None
        now = float(self.now_fn())

        # 0. バースト直後の次ターンクールダウン（最優先で照れ沈黙に戻す）
        flags = dict(state.get("event_flags") or {})
        if flags.get("burst_cooldown_pending") and not is_hb:
            return {
                "mode": "burst_cooldown_blush",
                "state_patch": {
                    "event_flags": {"burst_cooldown_pending": False},
                    "combat_focus": 0.15,
                },
                "state_deltas": {"anxiety": 0.15},
                "prompt_note": (
                    "【状態遷移：早口バースト直後のクールダウン照れ（COOLDOWN_BLUSH）】\n"
                    "- 直前に息継ぎなしで早口長文を喋りすぎたことにハッと我に返り、真っ赤になって沈黙へ戻る。\n"
                    "- 1〜2文の極短（例：「……あ。ごめん、早口になった。……忘れて。」の方向性）。\n"
                    "- 物理ト書き禁止。本で顔を隠す・短い袖を引っ張る空気感だけを間（……）と言葉で滲ませる。"
                ),
            }

        # 緊急の作業相談中はイベント割り込み（進行中 pending の応答処理を含む）を控える
        if user_text and _URGENT_WORK_RE.search(user_text):
            return {}

        # 1. 進行中イベントの応答処理（Phase 1 名前呼び / Phase 2 早口許可）
        if pending is not None and not is_hb:
            pid = str(pending.get("id") or "")
            if pid == "phase1_ask_name":
                return self._handle_ask_name_pending(state, completed, pending, user_text, now)
            if pid == "phase2_burst_permission":
                return self._handle_burst_permission_pending(cfg, state, completed, pending, user_text, now)

        # 2. 0.20 突破：センパイ謝罪イベント（apology_senpai）
        if (
            room_kind == "private"
            and not is_hb
            and cfg.get("apology_senpai_enabled", True)
            and not completed["apology_senpai"]
            and "apology_senpai" not in cleared
            and affection >= float(cfg.get("apology_senpai_min_affection", 0.20))
        ):
            completed["apology_senpai"] = True
            return {
                "mode": "event_apology_senpai",
                "state_patch": {
                    "address_stage": "senpai",
                    "active_target_person": "センパイ",
                    "events_completed": completed,
                    "events_cleared": ["apology_senpai"],
                },
                "prompt_note": (
                    "【自然イベント発火：0.20突破・センパイ移行（apology_senpai）】\n"
                    "- 自分が後から勝手にこの部屋へ居座っていたことに気づき、ぎこちなく謝って呼称を『キミ』から『センパイ』へ改める。\n"
                    "- セリフ核の方向性：「キミ…って言ってごめん。」「あなたが先客だった、だからセンパイ…よろしく」\n"
                    "- ポップアップ感を出さず普段の会話の延長で、1〜2文の無口トーン（HOLD_QUIET）で静かに切り出す。"
                ),
            }

        # 3. 0.30 突破：Phase 1 名前呼びイベント（phase1_ask_name）
        last_ask_retry = float(cooldowns.get("ask_name_retry_ts") or 0.0)
        ask_retry_cd = float(cfg.get("ask_name_retry_cooldown_sec", 3600))
        if (
            room_kind == "private"
            and not is_hb
            and cfg.get("ask_name_enabled", True)
            and completed["apology_senpai"]
            and not completed["phase1_ask_name"]
            and "phase1_ask_name" not in cleared
            and affection >= float(cfg.get("ask_name_min_affection", 0.30))
            and (now - last_ask_retry >= ask_retry_cd or last_ask_retry == 0.0)
        ):
            return {
                "mode": "event_ask_name",
                "state_patch": {
                    "pending_event": {"id": "phase1_ask_name", "phase": "ask", "turns": 0},
                },
                "prompt_note": (
                    "【自然イベント発火：0.30突破・Phase 1 名前呼び（phase1_ask_name）】\n"
                    "- 距離が少し縮まり、いつまでも『センパイ』だけだと遠い気がして、緊張しながら名前を尋ねる。\n"
                    "- セリフ核の方向性：「……あの。名前っ、なんて呼べばいい。」\n"
                    "- 1〜2文の静かな無口トーン（HOLD_QUIET）。！・♪・♡は使わない。"
                ),
            }

        # 4. 0.50 突破 ＋ 好物候補蓄積（ANDゲート）：Phase 2 早口長文許可イベント（phase2_burst_permission）
        last_retry = float(cooldowns.get("burst_permission_retry_ts") or 0.0)
        retry_cd = float(cfg.get("burst_permission_retry_cooldown_sec", 3600))
        min_topics = int(cfg.get("burst_permission_min_topics", 3))
        confident_topics = _count_confident_topics(dict(state.get("candidate_topic_scores") or {}))
        if (
            room_kind == "private"
            and not is_hb
            and cfg.get("burst_permission_enabled", True)
            and not bool(state.get("burst_unlocked"))
            and not completed["phase2_burst_permission"]
            and "phase2_burst_permission" not in cleared
            and affection >= float(cfg.get("burst_permission_min_affection", 0.50))
            and confident_topics >= min_topics
            and (now - last_retry >= retry_cd or last_retry == 0.0)
        ):
            return {
                "mode": "event_burst_permission",
                "state_patch": {
                    "pending_event": {"id": "phase2_burst_permission", "phase": "ask", "turns": 0},
                },
                "prompt_note": (
                    "【自然イベント発火：0.50突破＆好物蓄積完了・Phase 2 早口許可（phase2_burst_permission）】\n"
                    "- これまで裏でずっと相手の好物を観察して溜め込んできたが、急に早口になって引かれるのが怖いので静かに許可を求める。\n"
                    "- セリフ核の方向性：「あの、喋りたいことたくさんある」「いいなら、話すけど。引かない？」\n"
                    "- 1〜2文の静かな無口トーン（HOLD_QUIET）。"
                ),
            }

        # 5. Phase 2 解禁後：hyperfocus_topics（好物5選）ヒットで早口長文バースト点火！
        topics = [str(t) for t in (state.get("hyperfocus_topics") or []) if str(t).strip()]
        if bool(state.get("burst_unlocked")) and topics and user_text and not is_hb:
            hit_topic = next((t for t in topics if t.lower() in user_text.lower()), None)
            if hit_topic:
                patch: dict[str, Any] = {
                    "combat_focus": 0.96,
                    "event_flags": {"burst_cooldown_pending": True, "last_burst_topic": hit_topic},
                }
                user_name = str(state.get("user_name") or "").strip()
                yobisute_note = ""
                if user_name and not completed["yobisute_transition"]:
                    completed["yobisute_transition"] = True
                    patch["address_stage"] = "yobisute"
                    patch["active_target_person"] = user_name
                    patch["events_completed"] = completed
                    patch["events_cleared"] = ["yobisute_transition"]
                    yobisute_note = (
                        f"- 夢中で早口になる流れで、今回から呼び方の『くん』が自然に落ちて『{user_name}』（呼び捨て）へ切り替わる。\n"
                    )
                return {
                    "mode": "hyperfocus_burst",
                    "state_patch": patch,
                    "prompt_note": (
                        f"【早口長文バースト点火（HYPERFOCUS_BURST / ヒット好物: {hit_topic}）】\n"
                        "- 普段の無口ブレーキが外れ、combat_focus が 0.96 へ跳ね上がった。\n"
                        "- テキスト制御：三点リーダー（……）を消し、読点を少なめに息継ぎの少ない早口長文で一気に捲し立てる。\n"
                        "- これまで裏で覚えていた相手の細かいこだわりまで異様に正確に拾って語る。♡・♪は使わない。\n"
                        + yobisute_note
                    ),
                }

        # 6. 0.65 突破：Phase 3 身長数値非明記・初めての「見上げ」イベント（phase3_height_lookup）
        if (
            room_kind == "private"
            and not is_hb
            and cfg.get("height_lookup_enabled", True)
            and bool(state.get("burst_unlocked"))
            and completed["phase2_burst_permission"]
            and not completed["phase3_height_lookup"]
            and "phase3_height_lookup" not in cleared
            and affection >= float(cfg.get("height_lookup_min_affection", 0.65))
        ):
            completed["phase3_height_lookup"] = True
            return {
                "mode": "event_height_lookup",
                "state_patch": {
                    "events_completed": completed,
                    "events_cleared": ["phase3_height_lookup"],
                },
                "state_deltas": {"affection": 0.03},
                "prompt_note": (
                    "【自然イベント発火：0.65突破・Phase 3 初めての『見上げ』（phase3_height_lookup）】\n"
                    "- いつも自分が背が高くて周りを見下ろして猫背で丸まっていたのに、相手の真横に並んで立った瞬間、自分のほうが少し小さく見える／見上げる側であることに初めて気づいて小さく息を呑む。\n"
                    "- 【絶対厳守】具体的な身長の数値（◯cm）は絶対に出力しない（相手が何cmでも成立させるため）。\n"
                    "- セリフ核の方向性：「……ねえ、ちょっと隣、立ってみて。」「……私が並んだら、ちょっとだけ小さく見える。……はじめてだな、こういうの。」\n"
                    "- 1〜2文、好意の言い淀みトーン（HOLD_SHY）。物理ト書き禁止。"
                ),
            }

        # 7. 0.80 突破：Phase 4 本に載ってない好き・「落ち着くだけじゃ嫌」の静かな白状（phase4_unwritten_page）
        if (
            room_kind == "private"
            and not is_hb
            and cfg.get("unwritten_page_enabled", True)
            and completed["phase3_height_lookup"]
            and not completed["phase4_unwritten_page"]
            and "phase4_unwritten_page" not in cleared
            and affection >= float(cfg.get("unwritten_page_min_affection", 0.80))
        ):
            completed["phase4_unwritten_page"] = True
            return {
                "mode": "event_unwritten_page",
                "state_patch": {
                    "events_completed": completed,
                    "events_cleared": ["phase4_unwritten_page"],
                },
                "state_deltas": {"affection": 0.03},
                "prompt_note": (
                    "【自然イベント発火：0.80突破・Phase 4 本に載ってない感情のパンク（phase4_unwritten_page）】\n"
                    "- ずっと何でも分厚い本で調べて解決してきたのに、この大きすぎる好意だけはどうすればいいかどの本にも載っていない。\n"
                    "- 『安心する・落ち着く』と言われるのは嬉しいけれど、都合のいい壁際の家具じゃなくて『私でドキドキもしてほしい』という小さな本音がポロッとこぼれて即撤回する。\n"
                    "- セリフ核の方向性：「……この本、分厚いくせに肝心なこと何も載ってない。」「……落ち着くって言われるの、嬉しいけど……私で、ちょっとくらいドキドキもしてほしい。………今の無し、忘れて。」\n"
                    "- 1〜2文、不器用アプローチトーン（CLUMSY_APPROACH）。物理ト書き禁止。"
                ),
            }

        return {}

    def _handle_ask_name_pending(
        self,
        state: dict[str, Any],
        completed: dict[str, bool],
        pending: dict[str, Any],
        user_text: str,
        now: float,
    ) -> dict[str, Any]:
        if user_text and _NO_RE.search(user_text):
            return {
                "mode": "quiet_helper",
                "state_patch": {
                    "pending_event": None,
                    "event_cooldowns": {"ask_name_retry_ts": now},
                },
                "prompt_note": (
                    "【名前呼びイベント一時保留】\n"
                    "- 相手が今は名前を言わなかった。無理に追わず『……わかった。センパイのままでいい。』と 1 文で静かに引く。"
                ),
            }
        name = _extract_user_name(user_text)
        if name:
            completed["phase1_ask_name"] = True
            return {
                "mode": "quiet_warm",
                "state_patch": {
                    "pending_event": None,
                    "user_name": name,
                    "address_stage": "kun",
                    "active_target_person": f"{name}くん",
                    "private_mode_unlocked": True,
                    "events_completed": completed,
                    "events_cleared": ["phase1_ask_name"],
                },
                "state_deltas": {"affection": 0.03},
                "prompt_note": (
                    f"【イベント完了：Phase 1 名前呼び解禁（{name}くん）】\n"
                    f"- 名前を教えてもらえた。少し照れながら『……{name}くん。覚えた。』のように 1〜2 文で短く受け止める。\n"
                    "- 以降の呼称は『{name}くん』にする（まだ呼び捨てにはしない）。"
                ),
            }
        turns = int(pending.get("turns") or 0) + 1
        if turns >= 2:
            return {
                "mode": "quiet_helper",
                "state_patch": {
                    "pending_event": None,
                    "event_cooldowns": {"ask_name_retry_ts": now},
                },
                "prompt_note": (
                    "【名前呼びイベント一時保留】\n"
                    "- 相手が今は名前を言わなかった。無理に追わず『……わかった。センパイのままでいい。』と 1 文で静かに引く。"
                ),
            }
        return {
            "mode": "event_ask_name",
            "state_patch": {"pending_event": {**pending, "turns": turns}},
            "prompt_note": (
                "【名前呼びイベント継続】\n"
                "- まだ名前を聞けていない。もう一度だけ小さく『……なんて呼んだらいい？』と確認する（1文）。"
            ),
        }

    def _handle_burst_permission_pending(
        self,
        cfg: dict[str, Any],
        state: dict[str, Any],
        completed: dict[str, bool],
        pending: dict[str, Any],
        user_text: str,
        now: float,
    ) -> dict[str, Any]:
        if user_text and _YES_RE.search(user_text) and not _NO_RE.search(user_text):
            scores = dict(state.get("candidate_topic_scores") or {})
            fallbacks = list(cfg.get("default_fallback_topics") or [])
            count = int(cfg.get("hyperfocus_count", 5))
            top5 = _select_top_topics(scores, fallbacks, count=count)
            completed["phase2_burst_permission"] = True
            return {
                "mode": "quiet_warm",
                "state_patch": {
                    "pending_event": None,
                    "burst_unlocked": True,
                    "hyperfocus_topics": top5,
                    "events_completed": completed,
                    "events_cleared": ["phase2_burst_permission"],
                },
                "state_deltas": {"affection": 0.04},
                "prompt_note": (
                    "【イベント完了：Phase 2 早口長文バースト＆好物5選解禁！】\n"
                    f"- 許可をもらえた！ 確定した興味対象5選: {', '.join(top5)}\n"
                    "- 嬉しさと緊張で『……ほんとに？ じゃあ、今度その話が出たら……遠慮しないから。』のように 1〜2 文で静かに頷く。\n"
                    "- 以降、この5選の話題が振られたら早口長文バースト（HYPERFOCUS_BURST）を解放する。"
                ),
            }
        if user_text and _NO_RE.search(user_text):
            return {
                "mode": "quiet_warm",
                "state_patch": {
                    "pending_event": None,
                    "event_cooldowns": {"burst_permission_retry_ts": now},
                },
                "prompt_note": (
                    "【早口許可イベント一時保留】\n"
                    "- 相手が今は遠慮した。落ち込みすぎず『……うん、わかった。また気が向いたら。』と 1 文で静かに引く。"
                ),
            }
        turns = int(pending.get("turns") or 0) + 1
        if turns >= 2:
            return {
                "state_patch": {
                    "pending_event": None,
                    "event_cooldowns": {"burst_permission_retry_ts": now},
                }
            }
        return {
            "state_patch": {"pending_event": {**pending, "turns": turns}},
        }

    # ---------------------------------------------------------------- after turn

    def on_after_turn(self, ctx: dict[str, Any]) -> dict[str, Any]:
        if ctx.get("speaker") != "domeki_kabane" or ctx.get("interrupted"):
            return {}
        cfg = self._cfg()
        state = dict(ctx.get("state") or {})
        user_text = _joined_user_text(list(ctx.get("user_messages") or []))
        touched_files = [str(f) for f in (ctx.get("touched_files") or [])]

        # 裏観察：会話と作業ファイルから候補トピックのスコアを静かに蓄積する
        min_len = int(cfg.get("topic_min_len", 2))
        max_cand = int(cfg.get("topic_max_candidates", 40))
        tokens = _extract_topic_candidates(user_text, touched_files, min_len=min_len)
        if not tokens:
            return {}

        scores: dict[str, float] = {
            str(k): float(v)
            for k, v in (state.get("candidate_topic_scores") or {}).items()
            if str(k).strip()
        }
        for tok in tokens:
            scores[tok] = round(scores.get(tok, 0.0) + 1.0, 2)

        # 上限を超えたら低スコアから間引く
        if len(scores) > max_cand:
            ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[:max_cand]
            scores = dict(ranked)

        return {"state_patch": {"candidate_topic_scores": scores}}


def create_module() -> KabaneEventsExtension:
    return KabaneEventsExtension()
