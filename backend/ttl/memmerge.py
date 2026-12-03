"""記憶同期の非破壊マージ（外部依存ゼロ）。tools/memory_sync/merge_engine.py と同じ中身を本体に持つ。

原則:
- 削除は絶対に行わない（追記・ユニオンマージのみ）。
- diary_log.md は見出し（## ...）単位で重複排除しながら両側の記憶をすべて残す。
- state.json はタイムスタンプ比較＋累積フィールド保護（events_cleared ユニオン、private_mode_unlocked は OR）。
- 会話履歴（*.jsonl）は id ごとの和集合を ts 順に並べる（グループの履歴）。
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import Any, Optional

_HEADING_RE = re.compile(r"^(##\s+.+)$", re.MULTILINE)


def normalize_newlines(text: str) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip()).lower()


def _section_fingerprint(heading: str, body: str) -> str:
    """見出し＋本文先頭から安定キーを作る（同日複数エントリも区別しつつ同一エントリは重複排除）。"""
    h = _norm_ws(heading)
    # Markdown 強調記号や全角スペースの微小揺れ（Google Docs export 等）を吸収
    # 本文は全体で見る（先頭だけだと、同じ書き出しで後ろに追記された版を「同じ」として落とす）
    digest = hashlib.sha1(_body_key(body).encode("utf-8")).hexdigest()[:10]
    return f"{h}::{digest}"


def _body_key(body: str) -> str:
    """本文の比較用キー（Markdown 強調記号や空白の揺れを吸収）。"""
    return re.sub(r"[*`_#>\-・•\s]+", "", body or "").lower()


def _body_lines(body: str) -> set[str]:
    """本文を行ごとの比較用キーの集合にする（片方がもう片方の行を全部含むかを見る）。"""
    return {k for k in (_body_key(ln) for ln in normalize_newlines(body).split("\n")) if k}


def _heading_only_key(heading: str) -> str:
    # 日付＋タイトル見出し（例: "## 2026-11-24 00:30（dm:hiro_personal）"）の正規化
    return re.sub(r"[*`_#\s]+", "", heading or "").lower()


def parse_markdown_sections(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Markdown を (前置き preamble, [(見出し行, 本文), ...]) に分解する。"""
    norm = normalize_newlines(text)
    matches = list(_HEADING_RE.finditer(norm))
    if not matches:
        return norm.strip(), []
    preamble = norm[: matches[0].start()].strip()
    sections: list[tuple[str, str]] = []
    for idx, m in enumerate(matches):
        heading = m.group(1).strip()
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(norm)
        body = norm[start:end].strip()
        sections.append((heading, body))
    return preamble, sections


def render_markdown_sections(preamble: str, sections: list[tuple[str, str]]) -> str:
    parts: list[str] = []
    if preamble.strip():
        parts.append(preamble.strip())
    for heading, body in sections:
        block = f"{heading.strip()}\n\n{body.strip()}" if body.strip() else heading.strip()
        parts.append(block)
    return "\n\n".join(parts).strip() + "\n" if parts else ""


def merge_markdown_diary(
    base_text: str,
    incoming_text: str,
    *,
    extra_incoming_texts: Optional[list[str]] = None,
) -> tuple[str, dict[str, Any]]:
    """diary_log.md を非破壊ユニオンマージする。

    base_text を土台に、incoming_text（および extra_incoming_texts）にしか存在しない
    `## ` セクションだけを末尾へ追加する。同一見出しで片方の本文がもう片方を全部含む時はそちらを採用し、
    中身が別の時は両方を（同じ見出しの別の節として）残す。
    """
    base_pre, base_secs = parse_markdown_sections(base_text)
    inc_pre, inc_secs = parse_markdown_sections(incoming_text)

    preamble = base_pre if len(base_pre) >= len(inc_pre) else inc_pre

    merged: list[tuple[str, str]] = []
    seen_fp: set[str] = set()
    by_heading: dict[str, list[int]] = {}

    def _add(heading: str, body: str, is_incoming: bool) -> bool:
        fp = _section_fingerprint(heading, body)
        if fp in seen_fp:
            return False
        hk = _heading_only_key(heading)
        nb = _body_lines(body)
        for idx in by_heading.get(hk, []) if hk else []:
            ob = _body_lines(merged[idx][1])
            if nb <= ob:
                seen_fp.add(fp)  # もう入っている中身（同じか、その一部）
                return False
            if ob <= nb:
                merged[idx] = (heading, body)  # 同じ見出しに追記された版：前の中身を全部含むので置き換える
                seen_fp.add(fp)
                return is_incoming
        # 同じ見出しでも中身が別なら、どちらも落とさず別の節として残す
        seen_fp.add(fp)
        if hk:
            by_heading.setdefault(hk, []).append(len(merged))
        merged.append((heading, body))
        return is_incoming

    for h, b in base_secs:
        _add(h, b, is_incoming=False)

    added = 0
    for h, b in inc_secs:
        if _add(h, b, is_incoming=True):
            added += 1

    for extra in extra_incoming_texts or []:
        _, ex_secs = parse_markdown_sections(extra)
        for h, b in ex_secs:
            if _add(h, b, is_incoming=True):
                added += 1

    # セクション構造が無いプレーン文書同士のフォールバック
    if not merged:
        b_norm = normalize_newlines(base_text).strip()
        i_norm = normalize_newlines(incoming_text).strip()
        if not b_norm:
            return (i_norm + "\n" if i_norm else ""), {"added_sections": 1 if i_norm else 0, "changed": bool(i_norm)}
        if not i_norm or i_norm in b_norm:
            return b_norm + "\n", {"added_sections": 0, "changed": False}
        if b_norm in i_norm:
            return i_norm + "\n", {"added_sections": 1, "changed": True}
        out = b_norm + "\n\n---\n\n" + i_norm + "\n"
        return out, {"added_sections": 1, "changed": True}

    rendered = render_markdown_sections(preamble, merged)
    changed = normalize_newlines(rendered).strip() != normalize_newlines(base_text).strip()
    return rendered, {"added_sections": added, "total_sections": len(merged), "changed": changed}


def _parse_iso_ts(val: Any) -> float:
    if not val:
        return 0.0
    try:
        return datetime.fromisoformat(str(val).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def state_timestamp(state: dict[str, Any]) -> float:
    iso = _parse_iso_ts(state.get("last_updated_iso"))
    chat = float(state.get("last_chat_time") or 0.0)
    return max(iso, chat)


def merge_state_json(local_state: dict[str, Any], remote_state: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """state.json をタイムスタンプ＋累積フィールド保護で安全マージする。"""
    if not local_state:
        return dict(remote_state), bool(remote_state)
    if not remote_state:
        return dict(local_state), False

    l_ts = state_timestamp(local_state)
    r_ts = state_timestamp(remote_state)
    newer, older = (local_state, remote_state) if l_ts >= r_ts else (remote_state, local_state)

    merged = dict(older)
    merged.update(newer)

    # 不可逆・累積系フィールドは両側を保護
    if local_state.get("private_mode_unlocked") or remote_state.get("private_mode_unlocked"):
        merged["private_mode_unlocked"] = True

    ev_union: list[str] = []
    for src in (local_state, remote_state):
        for item in src.get("events_cleared") or []:
            s = str(item).strip()
            if s and s not in ev_union:
                ev_union.append(s)
    if ev_union or "events_cleared" in local_state or "events_cleared" in remote_state:
        merged["events_cleared"] = ev_union

    cd_merged: dict[str, float] = {}
    for src in (older, newer):
        for k, v in (src.get("event_cooldowns") or {}).items():
            try:
                cd_merged[str(k)] = max(cd_merged.get(str(k), 0.0), float(v))
            except (TypeError, ValueError):
                continue
    if cd_merged:
        merged["event_cooldowns"] = cd_merged

    for max_key in ("last_chat_time", "last_distill_time", "last_roll_time"):
        lv = local_state.get(max_key)
        rv = remote_state.get(max_key)
        if lv is not None or rv is not None:
            try:
                merged[max_key] = max(int(lv or 0), int(rv or 0))
            except (TypeError, ValueError):
                pass

    changed = merged != local_state
    return merged, changed


def merge_jsonl(local_text: str, remote_text: str) -> str:
    """1行1件の jsonl を id（無ければ行そのもの）で和集合にして、ts 順に並べる。壊れた行も消さずに残す。"""
    import json

    rows: dict[str, tuple[float, int, str]] = {}
    n = 0
    for text in (local_text, remote_text):
        for line in normalize_newlines(text).split("\n"):
            if not line.strip():
                continue
            n += 1
            try:
                obj = json.loads(line)
                key = str(obj.get("id")) if isinstance(obj, dict) and obj.get("id") else line.strip()
                ts = float(obj.get("ts") or 0) if isinstance(obj, dict) else 0.0
            except (ValueError, TypeError):
                key, ts = line.strip(), 0.0
            if key not in rows:
                rows[key] = (ts, n, line.rstrip())
    out = [r[2] for r in sorted(rows.values(), key=lambda r: (r[0], r[1]))]
    return "\n".join(out) + "\n" if out else ""


def merge_lines(ours: str, theirs: str) -> str:
    """行単位の非破壊マージ（difflib）。両方にある行は1回、片方にしかない行はその位置に残す。

    手元と同じ行を全部捨てる単純な和集合と違い、向こうで同じ行がもう一度書かれた（別の日の「- はい」など）分も落とさない。
    """
    import difflib

    o = normalize_newlines(ours).split("\n")
    t = normalize_newlines(theirs).split("\n")
    if o and o[-1] == "":
        o.pop()
    if t and t[-1] == "":
        t.pop()
    if o == t:
        return ours
    out: list[str] = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, o, t, autojunk=False).get_opcodes():
        if op == "equal":
            out.extend(o[i1:i2])
        else:
            out.extend(o[i1:i2])  # 手元にしかない行
            out.extend(t[j1:j2])  # 向こうにしかない行
    return "\n".join(out) + "\n" if out else ""


def merge_text(local: str, remote: str) -> str:
    """日記・state 以外の文字ファイル（landmine.md など）を合わせる。手元・向こうのどちらの行も落とさない。

    片方がもう片方の行を全部（同じ並びで）含む時はそちらの文字のまま返す（書き直しで行ったり来たりしない）。
    同じ長さでも向こう優先・手元優先のような偏りは持たない（本体と tools/memory_sync で同じ結果）。
    """
    merged = merge_lines(local, remote)
    if normalize_newlines(merged).strip() == normalize_newlines(local).strip():
        return local
    if normalize_newlines(merged).strip() == normalize_newlines(remote).strip():
        return remote
    return merged
