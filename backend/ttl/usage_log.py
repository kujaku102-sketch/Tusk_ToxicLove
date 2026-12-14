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


# 公開単価ベースの概算目安（USD / 1M tokens: input, cached_input, output）。厳密請求額ではない
_PRICING_PER_M: list[tuple[str, tuple[float, float, float]]] = [
    ("claude-opus", (15.0, 1.5, 75.0)),
    ("claude-sonnet", (3.0, 0.3, 15.0)),
    ("claude-haiku", (0.8, 0.08, 4.0)),
    ("gemini-3.5-flash-lite", (0.10, 0.025, 0.40)),
    ("gemini-2.5-flash-lite", (0.10, 0.025, 0.40)),
    ("flash-lite", (0.10, 0.025, 0.40)),
    ("flash", (0.30, 0.075, 2.50)),
    ("gemini-4", (2.50, 0.625, 10.0)),
    ("gemini-2.5-pro", (1.25, 0.31, 10.0)),
    ("gpt-4o-mini", (0.15, 0.075, 0.60)),
    ("gpt-4o", (2.50, 1.25, 10.0)),
    ("deepseek-reasoner", (0.55, 0.14, 2.19)),
    ("deepseek-chat", (0.27, 0.07, 1.10)),
    ("deepseek", (0.27, 0.07, 1.10)),
    ("mock", (0.0, 0.0, 0.0)),
]


def _est_usd(model: str, prompt: int, cached: int, output: int) -> float:
    low = str(model or "").lower()
    in_r, cache_r, out_r = 1.0, 0.25, 4.0
    for key, rates in _PRICING_PER_M:
        if key in low:
            in_r, cache_r, out_r = rates
            break
    uncached = max(0, prompt - cached)
    return (uncached * in_r + cached * cache_r + output * out_r) / 1_000_000.0


def summary_json(
    path: Path,
    *,
    days: int = 7,
    limits: Optional[dict[str, Any]] = None,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """GUI 使用量パネル向けの構造化集計（本日 / 直近N日 / キャラ×モデル別 / 概算コスト / 上限）。"""
    cur = time.time() if now is None else now
    today_str = time.strftime("%Y-%m-%d", time.localtime(cur))
    since_str = time.strftime("%Y-%m-%d", time.localtime(cur - max(1, int(days)) * 86400))

    def _blank() -> dict[str, Any]:
        return {"calls": 0, "prompt": 0, "cached": 0, "output": 0, "total": 0, "est_usd": 0.0}

    today = _blank()
    period = _blank()
    by_key: dict[tuple[str, str], dict[str, Any]] = {}

    for r in read(path):
        if r.get("event") != "usage":
            continue
        day = str(r.get("t") or "")[:10]
        if not day or day < since_str:
            continue
        prompt = int(r.get("prompt") or 0)
        cached = int(r.get("cached") or 0)
        output = int(r.get("output") or 0)
        total = int(r.get("total") or (prompt + output))
        who = str(r.get("who") or "-")
        model = str(r.get("model") or "-")
        cost = _est_usd(model, prompt, cached, output)

        for bucket in (period, today) if day == today_str else (period,):
            bucket["calls"] += 1
            bucket["prompt"] += prompt
            bucket["cached"] += cached
            bucket["output"] += output
            bucket["total"] += total
            bucket["est_usd"] += cost

        k = (who, model)
        row = by_key.setdefault(k, {"who": who, "model": model, **_blank()})
        row["calls"] += 1
        row["prompt"] += prompt
        row["cached"] += cached
        row["output"] += output
        row["total"] += total
        row["est_usd"] += cost

    def _finish(b: dict[str, Any]) -> dict[str, Any]:
        p = int(b["prompt"])
        b["cache_pct"] = round(int(b["cached"]) * 100 / p, 1) if p else 0.0
        b["est_usd"] = round(float(b["est_usd"]), 4)
        return b

    rows = [_finish(v) for v in sorted(by_key.values(), key=lambda x: x["total"], reverse=True)]
    lim = limits or {}
    return {
        "date": today_str,
        "days": int(days),
        "today": _finish(today),
        "period": _finish(period),
        "by_char": rows[:20],
        "limits": {
            "auto_daily_tokens": int(lim.get("auto_daily_tokens") or 0),
            "daily_tokens": int(lim.get("daily_tokens") or 0),
        },
        "est_note": "公開単価ベースの概算目安（埋め込み・検索・画像生成は含まない）",
    }
