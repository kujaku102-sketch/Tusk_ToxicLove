"""文脈キャッシュの効き目ログ（runtime/cache.jsonl）。

アダプタが「キャッシュを作った・使い回した・作れなかった・捨てた」と、応答ごとの
トークン数（入力のうちキャッシュから読んだ分）を1行ずつ JSON で書く。`ttl cache` で読む。

Gemini は2種類ある：
* explicit … TTL が cachedContents を作って載せた分（ペルソナ・地雷・フォーカス）
* implicit … Gemini が勝手に効かせる暗黙キャッシュ（同じ頭の入力が続くと cached_content_token_count が付く）
どちらも usage_metadata.cached_content_token_count に出るので、応答の行には両方の目印を残す。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Iterable, Optional

_log: Optional[Path] = None
# 今日（手元の日付）使ったトークン数。使いすぎの上限（settings の limits）に使う
_today: dict[str, Any] = {"date": "", "tokens": 0}


def configure(path: Optional[Path]) -> None:
    global _log
    _log = path
    _today.update(date="", tokens=0)
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        from .errors import rotate_if_big

        rotate_if_big(path)
        _seed_today(path)


def _seed_today(path: Path) -> None:
    """起動した日の分を、ログの終わりのほうから数え直す（再起動で上限が戻らないように）。"""
    day = time.strftime("%Y-%m-%d")
    total = 0
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            fh.seek(max(0, size - 8_000_000))  # 1日分には十分。古い分まで全部は読まない
            for raw in fh:
                if not raw.startswith(b'{"t": "' + day.encode()):
                    continue
                try:
                    row = json.loads(raw)
                except ValueError:
                    continue
                if row.get("event") == "usage":
                    total += int(row.get("total") or 0)
    except OSError:
        pass
    _today.update(date=day, tokens=total)


def today_tokens() -> int:
    """今日これまでに使ったトークン数（応答ごとの total の合計。埋め込み・検索・画像は入らない）。"""
    day = time.strftime("%Y-%m-%d")
    if _today["date"] != day:
        _today.update(date=day, tokens=0)
    return int(_today["tokens"])


def record(event: str, **fields: Any) -> dict[str, Any]:
    row = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event}
    row.update({k: v for k, v in fields.items() if v is not None})
    if event == "usage":
        today_tokens()  # 日付が変わっていたら 0 から
        _today["tokens"] += int(fields.get("total") or 0)
    if _log is not None:
        try:
            with _log.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            pass
    return row


def read(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def _n(v: Any) -> str:
    return f"{int(v or 0):,}"


def line(row: dict[str, Any]) -> str:
    """1行を人が読む形にする。"""
    t = str(row.get("t", ""))[11:19]
    who = f"{row.get('who', '-')} {row.get('model', '-')}"
    ev = row.get("event")
    if ev == "usage":
        prompt, cached = int(row.get("prompt") or 0), int(row.get("cached") or 0)
        pct = f"{cached * 100 // prompt}%" if prompt else "-"
        if row.get("cache"):
            kind = "明示" if cached else "明示のはずが0"
        else:
            kind = "暗黙" if cached else "なし"
        if row.get("forced"):
            kind += "（ツール強制の1回はキャッシュなし）"
        if row.get("cache_write"):
            kind += f"  キャッシュ書き込み {_n(row['cache_write'])}"
        return f"{t} {who}  入力 {_n(prompt)} のうちキャッシュ {_n(cached)} ({pct}) {kind}  出力 {_n(row.get('output'))}"
    if ev == "create":
        return (f"{t} {who}  キャッシュ作成 {row.get('name', '')}  {_n(row.get('tokens'))} トークン"
                f"  {row.get('ttl_sec', '-')}秒  {row.get('ms', '-')}ms")
    if ev == "reuse":
        return f"{t} {who}  キャッシュ使い回し {row.get('name', '')}  残り {row.get('left_sec', '-')}秒"
    if ev == "fail":
        return f"{t} {who}  キャッシュ作れず {row.get('reason', '')}"
    if ev == "drop":
        return f"{t} {who}  キャッシュ捨てた {row.get('reason', '')}"
    if ev == "skip":
        return f"{t} {who}  キャッシュなしで送信 {row.get('reason', '')}"
    return f"{t} {who}  {ev}"


def summary(rows: Iterable[dict[str, Any]]) -> list[str]:
    """キャラ×モデルごとの集計。"""
    agg: dict[tuple[str, str], dict[str, int]] = {}
    for r in rows:
        k = (str(r.get("who", "-")), str(r.get("model", "-")))
        a = agg.setdefault(k, {"calls": 0, "hits": 0, "explicit": 0, "prompt": 0, "cached": 0,
                               "create": 0, "reuse": 0, "fail": 0})
        ev = r.get("event")
        if ev == "usage":
            a["calls"] += 1
            a["prompt"] += int(r.get("prompt") or 0)
            c = int(r.get("cached") or 0)
            a["cached"] += c
            if c:
                a["hits"] += 1
            if r.get("cache"):
                a["explicit"] += 1
        elif ev in ("create", "reuse", "fail"):
            a[ev] += 1
    out = []
    for (who, model), a in sorted(agg.items()):
        pct = f"{a['cached'] * 100 // a['prompt']}%" if a["prompt"] else "-"
        out.append(f"{who} {model}  応答 {a['calls']} 回（キャッシュ効いた {a['hits']} 回、うち明示 {a['explicit']} 回）"
                   f"  入力 {_n(a['prompt'])} のうちキャッシュ {_n(a['cached'])} ({pct})"
                   f"  作成 {a['create']} / 使い回し {a['reuse']} / 失敗 {a['fail']}")
    return out
