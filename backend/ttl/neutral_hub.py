"""中立ハブとサバスちゃん（たすこの設計書 §3.8、docs/spec/13_neutral_hub.md）。

せんせーの日常と世の中の話題を、キャラの解釈を混ぜずに「事実と1〜3行の要点カード（シード）」にして
ユーザーデータの neutral_hub/seeds.json に貯める。キャラは Heartbeat で鳴る時に、まだ使っていないシードを
1枚だけ裏から受け取って「そういえばさー」と自分から話を広げる。

* 巡回するのはサバスちゃん（安いモデル。既定は claude-haiku-5-5、Anthropic のキーが無ければ Gemini の Flash-Lite）。
  新しい材料が無ければモデルは呼ばない（0円）。
* 材料（第1段）：
  - chat：TTL の会話のうち、せんせーが打った文だけ。部屋の名前・相手のキャラ名・@宛先は渡さない
  - inbox：neutral_hub/inbox/ に置かれた .txt / .md / .json / .eml（メール・買い物・クラウドの書き出しを置く口）。
    読んだら inbox/done/ へ移す
  - trend：設定の neutral_hub.feeds（RSS / Atom）の新しい記事
* モデルに渡す前に、メール・電話・長い番号・@宛先・URL のクエリ・API キーを伏せる（mask）。
* scope はコードが決める（モデルには決めさせない）：chat / inbox は PRIVATE_CORE、trend は PUBLIC_SAFE。
  PRIVATE_CORE のシードは個チャ解禁済み（private_mode_unlocked）のキャラにしか渡さない。
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import time
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from email import policy as email_policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any, Callable, Optional

from . import errors, secret_guard

SOURCES = ("chat", "inbox", "trend")
SCOPE_OF = {"chat": "PRIVATE_CORE", "inbox": "PRIVATE_CORE", "trend": "PUBLIC_SAFE"}
DEFAULT_MODELS = {"anthropic": "claude-haiku-5-5", "gemini": "gemini-3.5-flash-lite"}
INBOX_SUFFIXES = (".txt", ".md", ".json", ".eml")

MAX_CHAT_LINES = 60
MAX_BLOCK_CHARS = 3000
MAX_PROMPT_CHARS = 14000
MAX_FEED_ITEMS = 20
MAX_FEED_BYTES = 1_500_000
FEED_SEEN_KEEP = 300
REPORT_LEN = 20

# 吹き出しの決まり文句（モデルの実況が無い時）。半角カナで短く
LINES = {
    "peek": "ﾐﾏﾜﾘﾁｭｳ…",
    "sparkle": "ｼｰﾄﾞ ﾂｸｯﾀﾖ！",
    "idle": "ﾈﾀ ﾅｲﾖ…",
    "sleep": "ｽﾔｧ…",
    "happy": "ﾈﾀ ﾜﾀｼﾀﾖ！",
    "fail": "ﾐﾏﾜﾚﾅｶｯﾀ…",
    "nokey": "ｷｰ ｶﾞ ﾅｲﾖ…",
}

CRAWL_SYSTEM = """\
あなたは中立の記録係「サバスちゃん」。せんせー（ユーザー）の日常と世の中の話題を、あとで複数のキャラが
話のきっかけに使えるよう、短い要点カード（シード）にする。

守ること：
- キャラの解釈・感想・口調は混ぜない。書いてある事実と、そこから読める1〜3行の要点だけ
- [メール] [電話] [番号] [@相手] のように伏せてある所は、伏せたまま。推測で埋めない
- 誰に送った・誰と話したかは書かない（送り手がせんせーであることと中身だけ）
- 話のきっかけにならない物（定型の通知・広告・パスワードや認証コード・ただの挨拶）はカードにしない
- 1つの材料から作るカードは多くても2枚。全部で {max_seeds} 枚まで。無ければ 0 枚でいい

出力は JSON だけ。前置きもコードブロックも付けない。形はこれ：
{{"seeds": [{{"source": "chat | inbox | trend", "topic": "20字くらいの見出し", "summary": "1〜3文の要点",
  "tags": ["短いタグ", "..."]}}],
  "report": "いま見た物を半角カナ20字以内で実況（例：ｱﾘｴｸ ﾐﾃﾙﾖ…）"}}
"""


# ---------------------------------------------------------------------- 伏せる

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_URL = re.compile(r"https?://[^\s<>\"')\]]+")
_PHONE = re.compile(r"(?<!\d)(?:\+?\d{1,3}[-\s]?)?(?:\(?0\d{1,4}\)?[-\s]?)\d{1,4}[-\s]\d{3,4}(?!\d)")
_LONG_NUM = re.compile(r"(?<![\w.])\d[\d\s-]{6,}\d(?![\w.])")
_HANDLE = re.compile(r"(?<![\w@])@[^\s@、。,.!?！？「」()（）]{1,32}")
_HEADER = re.compile(r"^(?:to|cc|bcc|宛先|宛て先|あて先|送信先|reply-to)\s*[:：].*$", re.I | re.M)
_POSTAL = re.compile(r"〒\s?\d{3}-\d{4}|(?<![\d-])\d{3}-\d{4}(?![\d-])")


def mask(text: str) -> str:
    """モデルに渡す前に、宛先・連絡先・番号・キーを伏せる。URL はドメインと道だけ残す（クエリ・# は捨てる）。"""
    if not text:
        return ""
    s, _ = secret_guard.redact(text)
    s = _HEADER.sub("", s)
    s = _EMAIL.sub("[メール]", s)
    s = _URL.sub(lambda m: re.split(r"[?#]", m.group(0), maxsplit=1)[0], s)
    s = _PHONE.sub("[電話]", s)
    s = _POSTAL.sub("[番号]", s)
    s = _LONG_NUM.sub("[番号]", s)
    s = _HANDLE.sub("[@相手]", s)
    return s


# ---------------------------------------------------------------------- 置き場

class HubStore:
    """neutral_hub/ の seeds.json（シード）と state.json（どこまで読んだか）。"""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.seeds_file = self.root / "seeds.json"
        self.state_file = self.root / "state.json"
        self.inbox = self.root / "inbox"

    def ensure(self) -> None:
        self.inbox.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _read(path: Path, default: Any) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default

    @staticmethod
    def _write(path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, path)

    def seeds(self) -> list[dict[str, Any]]:
        data = self._read(self.seeds_file, [])
        if isinstance(data, dict):  # {"seeds": [...]} の形でも読む
            data = data.get("seeds") or []
        return [s for s in data if isinstance(s, dict) and s.get("id")]

    def save_seeds(self, seeds: list[dict[str, Any]]) -> None:
        self._write(self.seeds_file, seeds)

    def state(self) -> dict[str, Any]:
        data = self._read(self.state_file, {})
        return data if isinstance(data, dict) else {}

    def save_state(self, st: dict[str, Any]) -> None:
        self._write(self.state_file, st)

    def add(self, cards: list[dict[str, Any]], *, max_seeds: int = 500, now: Optional[float] = None) -> list[dict[str, Any]]:
        """カードを足す（見出しが同じものは足さない）。足したシードを返す。古いものから max_seeds を超えた分を捨てる。"""
        now = now or time.time()
        seeds = self.seeds()
        known = {_norm(s.get("topic", "")) for s in seeds[-300:]}
        stamp = time.strftime("%Y%m%d", time.localtime(now))
        created = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now))
        created = created[:-2] + ":" + created[-2:] if len(created) > 5 else created
        added = []
        for c in cards:
            key = _norm(c["topic"])
            if not key or key in known:
                continue
            known.add(key)
            seed = {"id": f"seed_{stamp}_{uuid.uuid4().hex[:6]}", "created_at": created, "source": c["source"],
                    "scope": SCOPE_OF[c["source"]], "topic": c["topic"], "summary": c["summary"],
                    "tags": c.get("tags") or [], "consumed_by": []}
            seeds.append(seed)
            added.append(seed)
        if added:
            self.save_seeds(seeds[-max(1, int(max_seeds)):])
        return added

    def pick(self, char_id: str, *, private_ok: bool, rng: Optional[random.Random] = None,
             max_age_days: float = 14.0, now: Optional[float] = None) -> Optional[dict[str, Any]]:
        """そのキャラがまだ使っていないシードを1枚（新しいものほど出やすい）。PRIVATE_CORE は private_ok の時だけ。"""
        rng = rng or random.Random()
        now = now or time.time()
        pool = []
        for s in self.seeds():
            if char_id in (s.get("consumed_by") or []):
                continue
            if s.get("scope") != "PUBLIC_SAFE" and not private_ok:
                continue
            if max_age_days and _age_days(s, now) > max_age_days:
                continue
            pool.append(s)
        if not pool:
            return None
        recent = pool[-5:]  # 新しい5枚から選ぶ（古いネタばかり振らないように）
        return rng.choice(recent)

    def consume(self, seed_id: str, char_id: str) -> None:
        seeds = self.seeds()
        for s in seeds:
            if s.get("id") == seed_id:
                by = list(s.get("consumed_by") or [])
                if char_id not in by:
                    by.append(char_id)
                s["consumed_by"] = by
                self.save_seeds(seeds)
                return

    def remove(self, seed_id: str) -> bool:
        seeds = self.seeds()
        rest = [s for s in seeds if s.get("id") != seed_id]
        if len(rest) == len(seeds):
            return False
        self.save_seeds(rest)
        return True


def _norm(s: str) -> str:
    return re.sub(r"[\s　、。・!！?？「」『』…]+", "", str(s or "")).lower()


def _age_days(seed: dict[str, Any], now: float) -> float:
    raw = str(seed.get("created_at") or "")
    try:
        ts = time.mktime(time.strptime(raw[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0.0
    return max(0.0, (now - ts) / 86400.0)


# ---------------------------------------------------------------------- 材料

def gather_chat(rooms: Any, since: float, *, now: Optional[float] = None) -> tuple[str, float]:
    """since より後に、せんせーが打った文だけ（部屋・相手は渡さない）。(材料, 次の since)"""
    lines: list[tuple[float, str]] = []
    newest = since
    for r in rooms.list():
        for m in rooms.history(r.room_id):
            ts = float(m.get("ts") or 0)
            if m.get("kind") != "user" or ts <= since:
                continue
            text = " ".join(str(m.get("text") or "").split())
            # 画面から付いた添付の札（[選択範囲] など）や、Heartbeat の札は材料にしない
            if not text or text.startswith("[HEARTBEAT_PING]"):
                continue
            lines.append((ts, text[:300]))
            newest = max(newest, ts)
    if not lines:
        return "", newest
    lines.sort()
    body = "\n".join(f"- {t}" for _, t in lines[-MAX_CHAT_LINES:])
    return body[-MAX_BLOCK_CHARS:], newest


def _read_inbox_file(p: Path) -> str:
    if p.suffix.lower() == ".eml":
        try:
            msg = BytesParser(policy=email_policy.default).parsebytes(p.read_bytes()[:MAX_FEED_BYTES])
        except Exception:  # 壊れたメールは本文だけ読めなくても先へ
            return ""
        part = msg.get_body(preferencelist=("plain", "html"))
        body = part.get_content() if part is not None else ""
        if part is not None and part.get_content_type() == "text/html":
            from .web import html_to_text

            body = html_to_text(body)[1]
        subject = str(msg.get("Subject") or "")
        return f"件名: {subject}\n{body}"  # From / To / Cc は渡さない
    try:
        return p.read_text(encoding="utf-8", errors="replace")[: MAX_BLOCK_CHARS * 2]
    except OSError:
        return ""


def gather_inbox(store: HubStore, limit: int = 5) -> list[tuple[Path, str]]:
    """inbox/ の新しいファイル（古い順に limit 個まで）。"""
    if not store.inbox.is_dir():
        return []
    files = sorted((p for p in store.inbox.iterdir() if p.is_file() and p.suffix.lower() in INBOX_SUFFIXES),
                   key=lambda p: p.stat().st_mtime)
    out = []
    for p in files[:limit]:
        text = _read_inbox_file(p).strip()
        out.append((p, text[:MAX_BLOCK_CHARS]))
    return out


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def parse_feed(raw: bytes) -> list[dict[str, str]]:
    """RSS 2.0 / RSS 1.0 / Atom の記事（title, summary, id）。読めなければ空。"""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return []
    items = []
    for node in root.iter():
        if _local(node.tag) not in ("item", "entry"):
            continue
        f: dict[str, str] = {}
        for ch in node:
            name = _local(ch.tag)
            text = (ch.text or "").strip()
            if name == "title":
                f["title"] = text
            elif name in ("description", "summary", "content") and "summary" not in f:
                f["summary"] = re.sub(r"<[^>]+>", " ", text)
            elif name == "link":
                f.setdefault("link", text or ch.get("href", ""))
            elif name in ("guid", "id"):
                f["id"] = text
        if f.get("title"):
            f["summary"] = " ".join(f.get("summary", "").split())[:240]
            f["id"] = f.get("id") or f.get("link") or f["title"]
            items.append(f)
    return items


def fetch_feed(url: str, *, timeout: float = 15.0, opener: Optional[Any] = None) -> bytes:
    from . import web

    url = web.check_url(url)
    opener = opener or urllib.request.build_opener(web._CheckedRedirect(web._resolve))
    req = urllib.request.Request(url, headers={"User-Agent": web.USER_AGENT,
                                               "Accept": "application/rss+xml,application/atom+xml,text/xml,*/*"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.read(MAX_FEED_BYTES)
    except urllib.error.HTTPError as exc:
        raise web.WebError(f"HTTP {exc.code}: {url}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise web.WebError(f"読めなかった: {getattr(exc, 'reason', exc)}") from exc


def gather_trend(feeds: list[str], seen: dict[str, list[str]],
                 fetch: Callable[[str], bytes] = fetch_feed) -> tuple[str, dict[str, list[str]]]:
    """各フィードの、まだ見ていない記事（全体で MAX_FEED_ITEMS まで）。(材料, 次の seen)"""
    lines: list[str] = []
    new_seen = {u: list(v) for u, v in seen.items() if u in feeds}
    for url in feeds:
        try:
            items = parse_feed(fetch(url))
        except Exception as exc:  # フィード1本が落ちても他は読む
            errors.minor("M371", "neutral_hub", "feed", url[:80], f"{type(exc).__name__}:{str(exc)[:120]}")
            continue
        known = set(new_seen.get(url) or [])
        first = url not in new_seen
        fresh = [it for it in items if it["id"] not in known]
        new_seen[url] = (list(known) + [it["id"] for it in fresh])[-FEED_SEEN_KEEP:]
        if first:
            fresh = fresh[:5]  # 初めてのフィードは新しい5本だけ（溜まっていた全部を一度に回さない）
        for it in fresh:
            if len(lines) >= MAX_FEED_ITEMS:
                break
            lines.append(f"- {it['title']}" + (f"：{it['summary']}" if it.get("summary") else ""))
    return "\n".join(lines), new_seen


# ---------------------------------------------------------------------- モデルの返事

def parse_cards(text: str, allowed: set[str], limit: int) -> tuple[list[dict[str, Any]], str]:
    """モデルの JSON からカードと実況を拾う。source が材料に無いもの・中身の無いものは捨てる。"""
    s = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", s, re.S)
    if fence:
        s = fence.group(1).strip()
    start, end = s.find("{"), s.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("JSON が見つからない")
    data = json.loads(s[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("JSON がオブジェクトじゃない")
    cards = []
    for c in data.get("seeds") or []:
        if not isinstance(c, dict):
            continue
        src = str(c.get("source") or "").strip()
        topic = " ".join(str(c.get("topic") or "").split())[:60]
        summary = " ".join(str(c.get("summary") or "").split())[:400]
        if src not in allowed or not topic or not summary:
            continue
        tags = [str(t).strip()[:16] for t in (c.get("tags") or []) if str(t).strip()][:5]
        # 伏せ字を戻させない：カード側にも同じ伏せをもう一度かける
        cards.append({"source": src, "topic": mask(topic), "summary": mask(summary), "tags": tags})
        if len(cards) >= limit:
            break
    report = " ".join(str(data.get("report") or "").split())[:REPORT_LEN]
    return cards, report


def pick_adapter(setting: str, environ: Optional[dict[str, str]] = None) -> Optional[str]:
    env = os.environ if environ is None else environ
    if setting and setting != "auto":
        return None if setting == "off" else setting
    if env.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    if env.get("GEMINI_API_KEY") or env.get("GOOGLE_API_KEY"):
        return "gemini"
    return None


def build_prompt(blocks: list[tuple[str, str]]) -> str:
    parts = []
    used = 0
    for src, body in blocks:
        chunk = f"## 材料（source: {src}）\n{body}\n"
        if used + len(chunk) > MAX_PROMPT_CHARS:
            chunk = chunk[: max(0, MAX_PROMPT_CHARS - used)]
        if not chunk:
            break
        parts.append(chunk)
        used += len(chunk)
    return "\n".join(parts)
