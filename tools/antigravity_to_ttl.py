"""Antigravity 生ログ (transcript_full.jsonl) を TTL の記憶・学習コーパスへ変換するパイプライン。

主な役割:
1. transcript_full.jsonl から「ユーザー発言・モデル Thinking・最終応答」を 1 ターン単位に集約する。
   - `<USER_REQUEST>` / `<ADDITIONAL_METADATA>` 等のシステムラッパを剥がし、純粋な発話だけを抽出する。
   - `--redact` / `--redact-file` で持ち出し不可の固有名詞・パスを置換し、安全に個人側へ移行できる。
2. Stage 1（決定論・即時・無料）:
   - TTL `corpus_log.py` (v1) 互換の月別 JSONL (`runtime/corpus/<char_id>/antigravity_<YYYY-MM>.jsonl`。本番の `<YYYY-MM>.jsonl` は上書きしない) を生成する。
   - TTL の `associative_routes.json` & `hints.py` でそのまま引き当てられる月別エピソード (`long_term_memory/episodes/<YYYY-MM>.md`) を生成する。
   - `associative_routes.json` の `routes` 配列へ月別エピソードのしおりを自動追加/更新する。
3. Stage 2（任意・Thinking -> キャラ本音 `inner` 翻訳用 Gemini Batch JSONL）:
   - `--emit-batch-jsonl` で、英語混じり・作業手順中心の `raw_thinking` をキャラの日本語 `inner` / `gate` / `mode` / `voice` / `tone_note` へ変換する Gemini Batch API リクエスト JSONL を吐き出す。
   - `--apply-batch-output` で、Batch 完了結果 JSONL を `corpus/<char_id>/*.jsonl` へマージ反映する。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_WRAPPER_TAG_RE = re.compile(
    r"<(?:ADDITIONAL_METADATA|CONTEXT_SUMMARY|USER_SETTINGS_CHANGE)>.*?</(?:ADDITIONAL_METADATA|CONTEXT_SUMMARY|USER_SETTINGS_CHANGE)>",
    re.DOTALL,
)
_FILE_URI_RE = re.compile(r"\[([^\]]+)\]\(file:///[^)]+\)")
_CODE_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_+-]{2,24}|[ァ-ヶー]{3,16}|[一-龥]{2,10}")

_STOP_KEYWORDS = {
    "USER_REQUEST", "ADDITIONAL_METADATA", "CONTEXT_SUMMARY", "file", "json", "jsonl",
    "これ", "それ", "あれ", "ここ", "そこ", "どこ", "なに", "なん", "今日", "昨日", "明日",
    "自分", "時間", "作業", "確認", "変更", "修正", "実装", "追加", "削除", "作成", "設定",
    "問題", "対応", "実行", "結果", "場合", "必要", "可能", "状態", "現在", "最初", "最後",
    "ファイル", "フォルダ", "コード", "エラー", "チャット", "メッセージ", "ちょっと", "感じ",
    "本当", "今回", "みたい", "やつ", "ところ", "もの", "こと", "ため", "わけ", "ほう",
    "The", "And", "For", "With", "That", "This", "From", "Have", "Not", "True", "False",
}

DEFAULT_MAX_CHUNK_CHARS = 1200


def extract_user_text(raw_content: str) -> str:
    """USER_INPUT の生文字列からシステムラッパを取り除き、純粋なユーザー発話を取り出す。"""
    if not raw_content:
        return ""
    m = _USER_REQ_RE.search(raw_content)
    if m:
        text = m.group(1)
    else:
        text = _WRAPPER_TAG_RE.sub("", raw_content)
    # ツール由来のメンション付加行などを簡潔に整える
    text = text.strip()
    return text


def clean_speech_text(raw_speech: str, *, strip_file_uris: bool = False) -> str:
    text = (raw_speech or "").strip()
    if strip_file_uris:
        text = _FILE_URI_RE.sub(r"\1", text)
    return text


def apply_redactions(text: str, rules: list[tuple[str, str]]) -> str:
    out = text
    for src, dst in rules:
        if src:
            out = out.replace(src, dst)
    return out


def load_redaction_rules(
    inline_rules: Iterable[str],
    redact_file: Optional[Path] = None,
) -> list[tuple[str, str]]:
    """`SRC=DST` 形式の置換ルールを読み込む（`=` 無しは `[REDACTED]` に置換）。"""
    rules: list[tuple[str, str]] = []
    raw_lines: list[str] = list(inline_rules or [])
    if redact_file and redact_file.is_file():
        raw_lines.extend(redact_file.read_text(encoding="utf-8").splitlines())
    for line in raw_lines:
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if "=" in s:
            src, dst = s.split("=", 1)
            rules.append((src, dst))
        else:
            rules.append((s, "[REDACTED]"))
    # 長い文字列から先に置換する
    rules.sort(key=lambda kv: -len(kv[0]))
    return rules


def parse_iso_month_and_local(ts_str: str) -> tuple[str, str, str]:
    """UTC/オフセット付き ISO 時刻を (YYYY-MM, YYYY-MM-DD HH:MM, ISO文字列) に変換する。"""
    s = (ts_str or "").strip()
    if not s:
        return ("unknown", "unknown", "")
    try:
        norm = s[:-1] + "+00:00" if s.endswith("Z") else s
        dt = datetime.fromisoformat(norm)
        local_dt = dt.astimezone() if dt.tzinfo else dt
        return (
            local_dt.strftime("%Y-%m"),
            local_dt.strftime("%Y-%m-%d %H:%M"),
            local_dt.isoformat(timespec="seconds"),
        )
    except ValueError:
        return (s[:7] if len(s) >= 7 else "unknown", s[:16].replace("T", " "), s)


def compact_thinking_to_provisional_inner(raw_thinking: str, max_chars: int = 380) -> str:
    """決定論 Stage 1 用: 英語/手順 Thinking から要点だけを暫定 `inner` に圧縮する。"""
    if not raw_thinking:
        return ""
    # 太字見出しや過度な改行を整理しつつ末尾(結論・直前判断)寄りも残す
    lines = [ln.strip() for ln in raw_thinking.splitlines() if ln.strip()]
    joined = " / ".join(lines)
    joined = re.sub(r"\s+", " ", joined).strip()
    if len(joined) <= max_chars:
        return joined
    head = joined[: int(max_chars * 0.55)].rstrip()
    tail = joined[-int(max_chars * 0.40) :].lstrip()
    return f"{head} ... {tail}"


def classify_provisional_mode(user_text: str, speech_text: str) -> tuple[str, str]:
    """ルールベースで暫定的な (gate, mode) を推定する。"""
    combined = f"{user_text}\n{speech_text}"
    if any(k in combined for k in ("テスト", "ビルド", "cargo", "pytest", "git", "実装", "設計", "仕様", "バグ", "PR")):
        return ("TECH_SYNC", "tech_partner")
    if any(k in combined for k in ("しんどい", "つらい", "悲しい", "疲れた", "病み", "熱", "愚痴", "理不尽")):
        return ("WARM_SUPPORT", "warm_support")
    if any(k in combined for k in ("笑", "w", "ｗ", "ぶはは", "あはは", "最古参", "姉貴")):
        return ("DRY_ROAST", "natural_core")
    return ("REALTALK", "natural_core")


def group_transcript_turns(
    transcript_path: Path,
    *,
    redactions: Optional[list[tuple[str, str]]] = None,
    strip_file_uris: bool = False,
) -> list[dict[str, Any]]:
    """transcript_full.jsonl を 1 会話ターン単位に集約する。"""
    rules = redactions or []
    turns: list[dict[str, Any]] = []
    cur: Optional[dict[str, Any]] = None

    def finalize(t: dict[str, Any]) -> None:
        user_txt = apply_redactions(extract_user_text(t["raw_user"]), rules)
        speech_txt = apply_redactions(
            clean_speech_text(t["responses"][-1] if t["responses"] else "", strip_file_uris=strip_file_uris),
            rules,
        )
        if not user_txt or not speech_txt:
            return
        raw_think = apply_redactions("\n---\n".join(t["thinkings"]), rules)
        month, local_hm, local_iso = parse_iso_month_and_local(t["ts"])
        turn_hash = hashlib.sha1(f"{local_iso}:{user_txt[:64]}".encode("utf-8")).hexdigest()[:10]
        turns.append(
            {
                "turn_id": f"agy_{month.replace('-', '')}_{len(turns)+1:05d}_{turn_hash}",
                "ts": local_iso or t["ts"],
                "month": month,
                "local_hm": local_hm,
                "user": user_txt,
                "raw_thinking": raw_think,
                "provisional_inner": compact_thinking_to_provisional_inner(raw_think),
                "speech": speech_txt,
                "step_index": t["step_index"],
                "had_tools": t["had_tools"],
            }
        )

    with transcript_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            obj = json.loads(s)
            tp = obj.get("type")
            if tp == "USER_INPUT":
                if cur is not None:
                    finalize(cur)
                cur = {
                    "step_index": obj.get("step_index"),
                    "ts": str(obj.get("created_at") or ""),
                    "raw_user": str(obj.get("content") or ""),
                    "thinkings": [],
                    "responses": [],
                    "had_tools": False,
                }
            elif cur is not None:
                th = str(obj.get("thinking") or "").strip()
                if th:
                    cur["thinkings"].append(th)
                if obj.get("tool_calls"):
                    cur["had_tools"] = True
                if tp == "PLANNER_RESPONSE" and not obj.get("tool_calls"):
                    c = str(obj.get("content") or "").strip()
                    if c:
                        cur["responses"].append(c)

    if cur is not None:
        finalize(cur)
    return turns


def build_corpus_record(
    turn: dict[str, Any],
    history_tail: list[dict[str, Any]],
    *,
    character_id: str,
    character_name: str,
    persona_hash: str = "",
    refined: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """TTL backend/ttl/corpus_log.py (v1) 互換レコードを構築する。"""
    gate, mode = classify_provisional_mode(turn["user"], turn["speech"])
    inner = turn["provisional_inner"]
    voice = {"joy": 0.55, "anger": 0.0, "sorrow": 0.0, "fun": 0.50}
    tone_note = f"imported_from_antigravity ({turn['local_hm']})"
    if refined:
        inner = str(refined.get("inner") or inner)
        gate = str(refined.get("gate") or gate)
        mode = str(refined.get("mode") or mode)
        if isinstance(refined.get("voice"), dict):
            voice = refined["voice"]
        if refined.get("tone_note"):
            tone_note = str(refined["tone_note"])

    meta: dict[str, Any] = {
        "inner": inner,
        "gate": gate,
        "mode": mode,
        "delta": {"affection": 0.0, "combat_focus": 0.0, "anxiety": 0.0, "boredom": 0.0},
        "voice": voice,
        "t13": False,
        "tone_note": tone_note,
    }
    if turn.get("raw_thinking"):
        meta["raw_thinking_digest"] = compact_thinking_to_provisional_inner(turn["raw_thinking"], max_chars=600)

    return {
        "v": 1,
        "type": "turn",
        "turn_id": turn["turn_id"],
        "ts": turn["ts"],
        "character_id": character_id,
        "room_id": "antigravity_imported",
        "room_kind": "private",
        "scope": "PRIVATE_CORE",
        "model_kind": "chat",
        "model": "antigravity-history",
        "is_heartbeat": False,
        "interrupted": False,
        "persona_hash": persona_hash,
        "state_before": {"mode": mode},
        "history_tail": history_tail,
        "user": turn["user"],
        "user_kind": "user",
        "meta": meta,
        "speech": turn["speech"],
        "final_mode": mode,
        "final_voice": voice,
        "used_tools": ["antigravity_tools"] if turn.get("had_tools") else [],
        "_character_name": character_name,
    }


def _digest_for_episode(text: str, limit: int = 280) -> str:
    # 巨大コードブロックを畳んで読みやすい記憶エピソードにする
    t = _CODE_FENCE_RE.sub("[code block]", text)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) <= limit:
        return t
    return t[: limit - 1].rstrip() + "…"


def _extract_top_keywords(turns: list[dict[str, Any]], top_k: int = 18) -> list[str]:
    cnt: Counter[str] = Counter()
    for tr in turns:
        for src in (tr["user"], tr["speech"]):
            for tok in _TOKEN_RE.findall(src):
                if tok in _STOP_KEYWORDS or tok.isdigit():
                    continue
                cnt[tok] += 1
    return [k for k, _ in cnt.most_common(top_k)]


AGY_CORPUS_PREFIX = "antigravity_"  # 変換分のコーパス：antigravity_<YYYY-MM>.jsonl（本番の <YYYY-MM>.jsonl とは別）


def _atomic_write_text(path: Path, text: str) -> None:
    """tmp に書いてから置き換える（途中で落ちても元のファイルを半端にしない）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _corpus_turn_ids(path: Path) -> set[str]:
    ids: set[str] = set()
    if not path.is_file():
        return ids
    for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            rec = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict) and rec.get("turn_id"):
            ids.add(str(rec["turn_id"]))
    return ids


def write_stage1_outputs(
    turns: list[dict[str, Any]],
    *,
    char_dir: Path,
    corpus_dir: Path,
    character_id: str,
    character_name: str,
    history_tail_turns: int = 4,
    emit_raw_thinking_archive: bool = True,
) -> dict[str, Any]:
    """Stage 1 出力（corpus_log JSONL + episodes/YYYY-MM.md + associative_routes 更新）を書き出す。"""
    by_month: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for tr in turns:
        by_month[tr["month"]].append(tr)

    char_corpus_dir = corpus_dir / character_id
    char_corpus_dir.mkdir(parents=True, exist_ok=True)

    for req_dir in ("00_AGENT", "10_SOURCE", "20_INTERPRETATION", "focus_cache", "long_term_memory"):
        (char_dir / req_dir).mkdir(parents=True, exist_ok=True)
    episodes_dir = char_dir / "long_term_memory" / "episodes"
    episodes_dir.mkdir(parents=True, exist_ok=True)

    written_corpus: list[str] = []
    written_episodes: list[str] = []
    route_entries: list[dict[str, Any]] = []

    rolling_history: list[dict[str, Any]] = []

    for month in sorted(by_month.keys()):
        month_turns = by_month[month]
        # 本番の月別コーパス（<YYYY-MM>.jsonl）はカーネルが Append-Only で書き足しているので触らない。
        # 変換分は別ファイル antigravity_<YYYY-MM>.jsonl に丸ごと書き直す（corpus_log.compile_dataset は *.jsonl を読む）。
        # 前の版で本番ファイルへ入れた turn_id は重ねて書かない。
        live_ids = _corpus_turn_ids(char_corpus_dir / f"{month}.jsonl")
        cpath = char_corpus_dir / f"{AGY_CORPUS_PREFIX}{month}.jsonl"
        out_lines: list[str] = []
        for tr in month_turns:
            tail = rolling_history[-(history_tail_turns * 2) :] if history_tail_turns > 0 else []
            rec = build_corpus_record(
                tr,
                tail,
                character_id=character_id,
                character_name=character_name,
            )
            if str(rec.get("turn_id")) not in live_ids:
                out_lines.append(json.dumps(rec, ensure_ascii=False) + "\n")
            # 履歴の尻尾は、重複で飛ばした分も含めてつなぐ
            rolling_history.append(
                {"role": "user", "kind": "user", "speaker": "user", "name": "大将", "text": tr["user"][:400]}
            )
            rolling_history.append(
                {
                    "role": "assistant",
                    "kind": "char",
                    "speaker": character_id,
                    "name": character_name,
                    "text": tr["speech"][:400],
                }
            )
        _atomic_write_text(cpath, "".join(out_lines))
        written_corpus.append(str(cpath))

        # episodes/YYYY-MM.md（TTL hints.py がキーワード＆全文検索で引き当てられる会話記憶索引）
        ep_path = episodes_dir / f"{month}.md"
        lines: list[str] = [
            f"# {character_name} 記憶アーカイブ ({month})",
            "",
            f"> Antigravity 記憶正本より抽出（全 {len(month_turns)} ターン / Thinking 抜粋付き）。",
            "",
        ]
        for tr in month_turns:
            lines.append(f"## {tr['local_hm']} | {tr['turn_id']}")
            lines.append(f"- **大将**: {_digest_for_episode(tr['user'], 240)}")
            if tr["provisional_inner"]:
                lines.append(f"- **裏思考**: {_digest_for_episode(tr['provisional_inner'], 220)}")
            lines.append(f"- **{character_name}**: {_digest_for_episode(tr['speech'], 320)}")
            lines.append("")
        ep_path.write_text("\n".join(lines), encoding="utf-8")
        written_episodes.append(str(ep_path))

        kws = _extract_top_keywords(month_turns, top_k=16)
        route_entries.append(
            {
                "id": f"episode_{month.replace('-', '_')}",
                "label": f"{month} 記憶ログ（{len(month_turns)}ターン）",
                "category": "episode",
                "scope": "PRIVATE_CORE",
                "file": f"long_term_memory/episodes/{month}.md",
                "keywords": kws,
                "fallback_mode": "tail",
                "description": f"{month} の対話・裏思考アーカイブ（{len(month_turns)}件）",
            }
        )

    # raw_thinking 付きのフル中間 JSONL（Stage 2 Batch 生成用）
    raw_archive_path = None
    if emit_raw_thinking_archive:
        raw_archive_path = char_corpus_dir / "antigravity_turns_raw.jsonl"
        with raw_archive_path.open("w", encoding="utf-8") as rfh:
            for tr in turns:
                rfh.write(json.dumps(tr, ensure_ascii=False) + "\n")

    # associative_routes.json があれば routes に episode_* を非破壊でマージする
    routes_file = char_dir / "focus_cache" / "associative_routes.json"
    if routes_file.is_file():
        try:
            rdata = json.loads(routes_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            rdata = {"schema_version": 1, "character_id": character_id, "routes": []}
        existing = [r for r in (rdata.get("routes") or []) if not str(r.get("id", "")).startswith("episode_")]
        rdata["routes"] = existing + route_entries
        _atomic_write_text(routes_file, json.dumps(rdata, ensure_ascii=False, indent=2) + "\n")

    return {
        "total_turns": len(turns),
        "months": sorted(by_month.keys()),
        "corpus_files": written_corpus,
        "episode_files": written_episodes,
        "raw_archive": str(raw_archive_path) if raw_archive_path else None,
        "routes_updated": str(routes_file) if routes_file.is_file() else None,
    }


def emit_stage2_batch_jsonl(
    raw_turns_jsonl: Path,
    out_batch_jsonl: Path,
    *,
    character_name: str,
    user_label: str = "大将",
    only_with_thinking: bool = True,
) -> int:
    """Stage 2 用: raw_thinking をキャラクター自身の日本語 `inner` / `gate` / `mode` / `voice` へ翻訳する Gemini Batch JSONL を生成する。"""
    system_instruction = (
        f"あなたは『{character_name}』の内面翻訳器である。"
        f"入力された会話ターン（{user_label}の発言・当時の英語混じり開発モノローグ raw_thinking・最終返答 speech）から、"
        "その瞬間にキャラクターが胸の奥で本当に感じていた日本語の本音（inner）と TTL <turn_meta> JSON を厳密に出力せよ。"
        "手順の羅列は削り、感情・関係性・認識の核心だけをキャラクター自身の一人称視点で簡潔に書くこと。"
    )
    schema_hint = (
        '{"inner":"日本語の本音(1〜3文)","gate":"TECH_SYNC|DRY_ROAST|WARM_SUPPORT|REALTALK",'
        '"mode":"natural_core|tech_partner|warm_support|dry_roast",'
        '"voice":{"joy":0.0,"anger":0.0,"sorrow":0.0,"fun":0.0},"tone_note":"短い一言要約"}'
    )

    out_batch_jsonl.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with raw_turns_jsonl.open("r", encoding="utf-8") as rfh, out_batch_jsonl.open("w", encoding="utf-8") as bfh:
        for line in rfh:
            s = line.strip()
            if not s:
                continue
            tr = json.loads(s)
            if only_with_thinking and not (tr.get("raw_thinking") or "").strip():
                continue
            prompt = (
                f"以下の履歴1ターンを TTL turn_meta JSON として返せ（コードブロック不要、JSONオブジェクト1個のみ）。\n"
                f"形式: {schema_hint}\n\n"
                f"[ts] {tr.get('local_hm')}\n"
                f"[{user_label}] {tr.get('user', '')[:700]}\n"
                f"[raw_thinking] {tr.get('raw_thinking', '')[:1400]}\n"
                f"[{character_name}] {tr.get('speech', '')[:800]}\n"
            )
            req = {
                "key": tr["turn_id"],
                "request": {
                    "system_instruction": {"parts": [{"text": system_instruction}]},
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generation_config": {"response_mime_type": "application/json", "temperature": 0.2},
                },
            }
            bfh.write(json.dumps(req, ensure_ascii=False) + "\n")
            count += 1
    return count


def apply_stage2_batch_output(batch_output_jsonl: Path, char_corpus_dir: Path) -> int:
    """Gemini Batch API の結果 JSONL を読み込み、corpus/<char_id>/<YYYY-MM>.jsonl の `meta` を更新する。"""
    refined_by_id: dict[str, dict[str, Any]] = {}
    with batch_output_jsonl.open("r", encoding="utf-8") as bfh:
        for line in bfh:
            s = line.strip()
            if not s:
                continue
            row = json.loads(s)
            key = str(row.get("key") or "").strip()
            if not key:
                continue
            resp = row.get("response") or {}
            cands = resp.get("candidates") or []
            if not cands:
                continue
            parts = ((cands[0].get("content") or {}).get("parts")) or []
            text = "".join(str(p.get("text") or "") for p in parts).strip()
            if not text:
                continue
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    refined_by_id[key] = parsed
            except json.JSONDecodeError:
                continue

    if not refined_by_id:
        return 0

    updated = 0
    # 変換分（antigravity_<YYYY-MM>.jsonl）と、前の版が本番の <YYYY-MM>.jsonl へ入れた分
    cpaths = sorted(char_corpus_dir.glob(f"{AGY_CORPUS_PREFIX}20*.jsonl")) + sorted(char_corpus_dir.glob("20*.jsonl"))
    for cpath in cpaths:
        rows = [json.loads(ln) for ln in cpath.read_text(encoding="utf-8").splitlines() if ln.strip()]
        changed = False
        for rec in rows:
            tid = rec.get("turn_id")
            if tid in refined_by_id:
                ref = refined_by_id[tid]
                meta = dict(rec.get("meta") or {})
                for k in ("inner", "gate", "mode", "voice", "tone_note"):
                    if k in ref and ref[k] is not None:
                        meta[k] = ref[k]
                rec["meta"] = meta
                if isinstance(ref.get("mode"), str):
                    rec["final_mode"] = ref["mode"]
                if isinstance(ref.get("voice"), dict):
                    rec["final_voice"] = ref["voice"]
                updated += 1
                changed = True
        if changed:
            _atomic_write_text(cpath, "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")
    return updated


def _default_ttl_home() -> Path:
    env = os.environ.get("TTL_HOME")
    if env:
        return Path(env)
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "Tusk_ToxicLove"
    return Path.home() / "AppData" / "Roaming" / "Tusk_ToxicLove"


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Antigravity transcript_full.jsonl -> TTL 記憶・コーパス変換ツール")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("convert", help="Stage 1: transcript_full.jsonl から corpus/ と episodes/ を即時生成")
    p1.add_argument("--input", required=True, type=Path, help="transcript_full.jsonl のパス")
    p1.add_argument("--char-id", default="aneki", help="TTL character_id")
    p1.add_argument("--char-name", default="姉貴", help="表示名")
    p1.add_argument("--ttl-home", type=Path, default=None, help="TTL ユーザーデータ置き場 (既定: TTL_HOME or %%APPDATA%%/Tusk_ToxicLove)")
    p1.add_argument("--redact", action="append", default=[], help="置換ルール SRC=DST (複数指定可)")
    p1.add_argument("--redact-file", type=Path, default=None, help="置換ルールファイル")
    p1.add_argument("--strip-file-uris", action="store_true", help="応答内の file:/// リンクをラベルのみへ簡約")

    p2 = sub.add_parser("emit-batch", help="Stage 2 前段: Thinking -> inner 翻訳用 Gemini Batch JSONL を生成")
    p2.add_argument("--raw-turns", required=True, type=Path, help="Stage 1 で出力された antigravity_turns_raw.jsonl")
    p2.add_argument("--out", required=True, type=Path, help="出力 Batch リクエスト JSONL パス")
    p2.add_argument("--char-name", default="姉貴")
    p2.add_argument("--user-label", default="大将")

    p3 = sub.add_parser("apply-batch", help="Stage 2 後段: Gemini Batch 結果 JSONL を corpus/*.jsonl へ統合")
    p3.add_argument("--batch-output", required=True, type=Path)
    p3.add_argument("--corpus-dir", required=True, type=Path)

    args = ap.parse_args(argv)
    if args.cmd == "convert":
        home = args.ttl_home or _default_ttl_home()
        char_dir = home / "characters" / args.char_id
        corpus_dir = home / "runtime" / "corpus"
        rules = load_redaction_rules(args.redact, args.redact_file)
        turns = group_transcript_turns(args.input, redactions=rules, strip_file_uris=args.strip_file_uris)
        summary = write_stage1_outputs(
            turns,
            char_dir=char_dir,
            corpus_dir=corpus_dir,
            character_id=args.char_id,
            character_name=args.char_name,
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "emit-batch":
        n = emit_stage2_batch_jsonl(
            args.raw_turns,
            args.out,
            character_name=args.char_name,
            user_label=args.user_label,
        )
        print(f"EMITTED_BATCH_REQUESTS={n} -> {args.out}")
        return 0

    if args.cmd == "apply-batch":
        n = apply_stage2_batch_output(args.batch_output, args.corpus_dir)
        print(f"UPDATED_CORPUS_RECORDS={n}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
