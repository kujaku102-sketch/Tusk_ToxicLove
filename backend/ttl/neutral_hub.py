"""中立ハブとサバスちゃん（たすこの設計書 §3.8、docs/spec/13_neutral_hub.md）。

ユーザーの日常と世の中の話題を、キャラの解釈・呼称を一切混ぜずに「事実と1〜3行の要点カード（シード）」にして
ユーザーデータの neutral_hub/seeds.json に貯める。さらに性能解放モード（powerup）では、キャラやユーザーから
直接依頼を受けてタスク付箋（stickies.json）の管理や内蔵ブラウザ／Web の下調べを行う。

* 巡回するのはサバスちゃん（安いモデル。既定は claude-haiku-5-5、Anthropic のキーが無ければ Gemini の Flash-Lite）。
  新しい材料が無ければモデルは呼ばない（0円）。
* 材料：
  - chat：TTL の会話のうち、ユーザーが打った文だけ。部屋の名前・相手のキャラ名・@宛先は渡さない
  - inbox：neutral_hub/inbox/ に置かれた .txt / .md / .json / .eml。読んだら inbox/done/ へ移す
  - trend：設定の neutral_hub.feeds（RSS / Atom）の新しい記事
  - browser：設定の neutral_hub.browser_urls を内蔵ブラウザで流し読み（接続中かつ hands_off でない時のみ）
  - github：設定の neutral_hub.github_repos（＋memory_sync 登録リポ）の直近コミット・PR・Issue を gh api で流し見
* モデルに渡す前に、メール・電話・長い番号・@宛先・URL のクエリ・API キーを伏せる（mask）。
* scope はコードが決める（モデルには決めさせない）：chat / inbox / github / browser_private は PRIVATE_CORE、
  trend / browser は PUBLIC_SAFE。PRIVATE_CORE のシードは個チャ解禁済み（private_mode_unlocked）のキャラにしか渡さない。
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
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

SOURCES = ("chat", "inbox", "trend", "browser", "browser_private", "github", "screen")
SCOPE_OF = {
    "chat": "PRIVATE_CORE",
    "inbox": "PRIVATE_CORE",
    "trend": "PUBLIC_SAFE",
    "browser": "PUBLIC_SAFE",
    "browser_private": "PRIVATE_CORE",
    "github": "PRIVATE_CORE",
    "screen": "PRIVATE_CORE",
}
DEFAULT_MODELS = {"anthropic": "claude-haiku-5-5", "gemini": "gemini-3.5-flash-lite", "openai_compat": "gpt-4o-mini"}
INBOX_SUFFIXES = (".txt", ".md", ".json", ".eml")
SABBATH_WHO = {"name": "サバスちゃん", "color": "#ff4da6"}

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
    "powerup": "ｾｲﾉｳ ｶｲﾎｳ！",
    "research": "ｼﾗﾍﾞﾃﾙﾖ！",
    "watch": "ｶﾞﾒﾝ ﾐﾃﾙﾖ…",
    "screen": "ｶﾞﾒﾝ ﾄｯﾃｷﾀﾖ！",
    "sticky": "ﾌｾﾝ ﾊｯﾀﾖ！",
    "done": "ｶﾝﾘｮｳ ｼﾀﾖ！",
    "fail": "ﾐﾏﾜﾚﾅｶｯﾀ…",
    "nokey": "ｷｰ ｶﾞ ﾅｲﾖ…",
}

CRAWL_SYSTEM = """\
あなたは中立の記録係「サバスちゃん」。ユーザーの日常と世の中の話題を、あとで複数のキャラが
話のきっかけに使えるよう、短い要点カード（シード）にする。

守ること：
- キャラの解釈・感想・口調は混ぜない。書いてある事実と、そこから読める1〜3行の要点だけ
- キャラ固有の呼び名・あだ名・敬称は一切使わず、主語が必要なら必ず中立に「ユーザー」と書く
- [メール] [電話] [番号] [@相手] のように伏せてある所は、伏せたまま。推測で埋めない
- 誰に送った・誰と話したかは書かない（送り手がユーザーであることと中身だけ）
- 話のきっかけにならない物（定型の通知・広告・パスワードや認証コード・ただの挨拶）はカードにしない
- 1つの材料から作るカードは多くても2枚。全部で {max_seeds} 枚まで。無ければ 0 枚でいい

出力は JSON だけ。前置きもコードブロックも付けない。形はこれ：
{{"seeds": [{{"source": "chat | inbox | trend | browser | browser_private | github", "topic": "20字くらいの見出し", "summary": "1〜3文の要点",
  "tags": ["短いタグ", "..."]}}],
  "report": "いま見た物を半角カナ20字以内で実況（例：ﾄﾚﾝﾄﾞ ﾐﾃﾙﾖ…）"}}
"""

COMMAND_SYSTEM = """\
あなたは使い魔サブエージェント「サバスちゃん」。ユーザーからの短い命令を解釈し、実行すべきアクションを JSON だけで返す。
使える action：
- "crawl": いま巡回してネタを集める
- "sticky_add": タスク付箋を貼る（"text": 付箋の内容）
- "sticky_done": 付箋を完了にする（"target": 付箋IDまたはキーワード）
- "research": 話題やURLを調べる（"query": 調べる内容, "url": URLがあれば）
- "add_url": 巡回URLリストに足す（"url": "https://...", "private": false）
- "add_repo": GitHub流し見リポを足す（"repo": "owner/repo"）
- "screen_watch": 指定ウィンドウの画面を撮って見せる（"title": ウィンドウ名, "mode": "still" または "burst"）
- "add_screen": 画面見守りリストにウィンドウ名を足す（"title": ウィンドウ名）
- "reply": ツール操作が不要な短い返答（"reply": 1〜2文の簡潔な返答）

出力は JSON だけ（コードブロックなし）：
{{"action": "...", "text": "", "target": "", "query": "", "url": "", "repo": "", "title": "", "mode": "still", "private": false, "reply": "", "report": "半角カナ20字以内"}}
"""

RESEARCH_SYSTEM = """\
あなたは中立の下調べ係「サバスちゃん」。渡された検索結果やページ本文から、質問に対する事実と要点を
3〜6行で簡潔にまとめる。キャラ固有の口調や呼び名は混ぜず、主語が必要なら「ユーザー」と書く。根拠となる URL があれば末尾に添える。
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
        self.stickies_file = self.root / "stickies.json"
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
            src_raw = str(c["source"])
            norm_src = "browser" if src_raw == "browser_private" else src_raw
            seed = {"id": f"seed_{stamp}_{uuid.uuid4().hex[:6]}", "created_at": created, "source": norm_src,
                    "scope": SCOPE_OF[src_raw], "topic": c["topic"], "summary": c["summary"],
                    "tags": c.get("tags") or [], "consumed_by": []}
            if c.get("origin_room"):
                seed["origin_room"] = str(c["origin_room"])
            if c.get("artifact_path"):
                seed["artifact_path"] = str(c["artifact_path"])
            if c.get("workspace"):
                seed["workspace"] = str(c["workspace"])
            if c.get("window"):
                seed["window"] = str(c["window"])
            seeds.append(seed)
            added.append(seed)
        if added:
            self.save_seeds(seeds[-max(1, int(max_seeds)):])
        return added

    def pick(self, char_id: str, *, private_ok: bool, rng: Optional[random.Random] = None,
             max_age_days: float = 14.0, now: Optional[float] = None,
             exclude_recent_room: Optional[str] = None, recent_room_window_sec: float = 7200.0) -> Optional[dict[str, Any]]:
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
            if exclude_recent_room and s.get("origin_room") == exclude_recent_room:
                if _age_days(s, now) * 86400.0 < recent_room_window_sec:
                    continue
            pool.append(s)
        if not pool:
            return None
        recent = pool[-5:]  # 新しい5枚から選ぶ（古いネタばかり振らないように）
        return rng.choice(recent)

    # ---- タスク付箋（stickies.json：性能解放モードの監視メモ）

    def stickies(self, *, include_done: bool = False) -> list[dict[str, Any]]:
        data = self._read(self.stickies_file, [])
        if not isinstance(data, list):
            return []
        rows = [x for x in data if isinstance(x, dict) and x.get("id")]
        return rows if include_done else [x for x in rows if not x.get("done")]

    def save_stickies(self, rows: list[dict[str, Any]]) -> None:
        self._write(self.stickies_file, rows[-60:])

    def add_sticky(self, text: str, *, owner: str = "user", now: Optional[float] = None) -> dict[str, Any]:
        body = " ".join(str(text or "").split())[:200]
        if not body:
            raise ValueError("付箋の内容が空だよ")
        now = now or time.time()
        rows = self.stickies(include_done=True)
        item = {
            "id": f"st_{uuid.uuid4().hex[:6]}",
            "text": body,
            "owner": str(owner or "user"),
            "created_at": int(now),
            "done": False,
        }
        rows.append(item)
        self.save_stickies(rows)
        return item

    def complete_sticky(self, target: str, *, now: Optional[float] = None) -> Optional[dict[str, Any]]:
        q = str(target or "").strip().lower()
        if not q:
            return None
        now = now or time.time()
        rows = self.stickies(include_done=True)
        hit = None
        for x in rows:
            if x.get("done"):
                continue
            if str(x.get("id", "")).lower() == q or q in str(x.get("text", "")).lower():
                x["done"] = True
                x["done_at"] = int(now)
                hit = x
                break
        if hit is not None:
            self.save_stickies(rows)
        return hit

    def remove_sticky(self, sticky_id: str) -> bool:
        rows = self.stickies(include_done=True)
        rest = [x for x in rows if x.get("id") != sticky_id]
        if len(rest) == len(rows):
            return False
        self.save_stickies(rest)
        return True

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
    """since より後に、ユーザーが打った文だけ（部屋・相手は渡さない）。(材料, 次の since)"""
    body, newest, _ = gather_chat_with_origin(rooms, since, now=now)
    return body, newest


def gather_chat_with_origin(rooms: Any, since: float, *, now: Optional[float] = None) -> tuple[str, float, Optional[str]]:
    """since より後にユーザーが打った文を集める。1ルームだけの発言なら origin_room も返す（直後の同室オウム返し回避用）。"""
    lines: list[tuple[float, str, str]] = []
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
            lines.append((ts, text[:300], r.room_id))
            newest = max(newest, ts)
    if not lines:
        return "", newest, None
    lines.sort()
    tail = lines[-MAX_CHAT_LINES:]
    room_set = {rid for _, _, rid in tail}
    origin = next(iter(room_set)) if len(room_set) == 1 else None
    body = "\n".join(f"- {t}" for _, t, _ in tail)
    return body[-MAX_BLOCK_CHARS:], newest, origin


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


def pick_adapters(setting: str, environ: Optional[dict[str, str]] = None) -> list[str]:
    env = os.environ if environ is None else environ
    if setting and setting != "auto":
        return [] if setting == "off" else [setting]
    out: list[str] = []
    if env.get("ANTHROPIC_API_KEY"):
        out.append("anthropic")
    if env.get("GEMINI_API_KEY") or env.get("GOOGLE_API_KEY"):
        out.append("gemini")
    if env.get("OPENAI_API_KEY"):
        out.append("openai_compat")
    return out


def pick_adapter(setting: str, environ: Optional[dict[str, str]] = None) -> Optional[str]:
    cands = pick_adapters(setting, environ)
    return cands[0] if cands else None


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


# ---------------------------------------------------------------------- GitHub 流し見 ＆ 内蔵ブラウザ巡回


def gather_github(
    repos: list[str],
    seen: dict[str, str],
    *,
    api: Optional[Callable[..., Any]] = None,
) -> tuple[str, dict[str, str]]:
    """認証済み GitHub リポの直近コミット・PR 変更を gh api で流し見する（前回 SHA 以降の新着だけ）。"""
    from . import memtargets

    runner = api or memtargets.gh_api
    new_seen = {k: str(v) for k, v in (seen or {}).items()}
    lines: list[str] = []
    cleaned = []
    for r in repos or []:
        parsed = memtargets.parse_repo(str(r))
        if parsed:
            slug = f"{parsed[0]}/{parsed[1]}"
            if slug not in cleaned:
                cleaned.append(slug)

    for slug in cleaned[:8]:
        last_sha = new_seen.get(slug, "")
        try:
            commits = runner(f"repos/{slug}/commits?per_page=5")
        except Exception as exc:
            errors.minor("M371", "neutral_hub", "github", slug, f"{type(exc).__name__}:{str(exc)[:120]}")
            continue
        if isinstance(commits, list) and commits:
            head_sha = str(commits[0].get("sha") or "")[:12]
            fresh_commits = []
            for cm in commits:
                sha = str(cm.get("sha") or "")[:12]
                if not sha or sha == last_sha:
                    break
                msg = str(((cm.get("commit") or {}).get("message") or "")).splitlines()[0].strip()
                if msg:
                    fresh_commits.append(f"{sha}: {msg[:100]}")
                if not last_sha and len(fresh_commits) >= 3:
                    break  # 初回は直近3件だけ
            if head_sha:
                new_seen[slug] = head_sha
            if fresh_commits:
                lines.append(f"[{slug}] 新着コミット: " + " / ".join(fresh_commits))

        # 直近の PR（あれば上位3件の更新だけ）
        try:
            pulls = runner(f"repos/{slug}/pulls?state=all&sort=updated&direction=desc&per_page=3")
        except Exception:
            pulls = None
        if isinstance(pulls, list) and pulls:
            pr_key = f"{slug}#pr"
            last_pr = new_seen.get(pr_key, "")
            top_stamp = f"{pulls[0].get('number')}:{pulls[0].get('updated_at')}"
            if top_stamp != last_pr:
                new_seen[pr_key] = top_stamp
                titles = [f"#{p.get('number')}({p.get('state')}) {str(p.get('title') or '')[:80]}" for p in pulls[:3]]
                if last_pr or not lines:
                    lines.append(f"[{slug}] PR動向: " + " / ".join(titles))

    return "\n".join(lines)[:MAX_BLOCK_CHARS], new_seen


def _normalize_browser_entries(entries: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen_u: set[str] = set()
    for item in entries or []:
        if isinstance(item, str):
            u = item.strip()
            priv, label = False, ""
        elif isinstance(item, dict):
            u = str(item.get("url") or "").strip()
            priv = bool(item.get("private", False))
            label = str(item.get("label") or "").strip()
        else:
            continue
        if not u.startswith(("http://", "https://")) or u in seen_u:
            continue
        seen_u.add(u)
        out.append({"url": u, "private": priv, "label": label})
    return out


async def gather_browser(
    browser_hub: Any,
    entries: list[Any],
    seen_hashes: dict[str, str],
) -> tuple[str, str, dict[str, str]]:
    """内蔵ブラウザが接続中かつ hands_off でない時だけ巡回 URL を読み取る。(public_body, private_body, new_hashes)"""
    new_hashes = {k: str(v) for k, v in (seen_hashes or {}).items()}
    if browser_hub is None or not getattr(browser_hub, "available", False):
        return "", "", new_hashes
    targets = _normalize_browser_entries(entries)
    if not targets:
        return "", "", new_hashes

    pub_parts: list[str] = []
    priv_parts: list[str] = []
    for item in targets[:5]:
        u = item["url"]
        try:
            await browser_hub.call("open", {"url": u}, who=SABBATH_WHO, timeout=25.0)
            page = await browser_hub.call("read", {"scope": "view"}, who=SABBATH_WHO, timeout=20.0)
        except Exception as exc:
            msg = str(exc)
            # ユーザーがブラウザ操作中（hands_off）や閉じている時は邪魔せず静かに撤退
            if "触らないで" in msg or "hands_off" in msg or "開いてない" in msg or "closed" in msg:
                break
            errors.minor("M371", "neutral_hub", "browser", u[:80], msg[:140])
            continue
        title = str(page.get("title") or item["label"] or u).strip()[:100]
        text = " ".join(str(page.get("text") or "").split())[:900]
        if not text:
            continue
        digest = hashlib.sha256(f"{title}\n{text[:400]}".encode("utf-8")).hexdigest()[:12]
        if new_hashes.get(u) == digest:
            continue
        new_hashes[u] = digest
        block = f"- [{title}] ({u.split('?', 1)[0]}): {text[:500]}"
        if item["private"]:
            priv_parts.append(block)
        else:
            pub_parts.append(block)
    return "\n".join(pub_parts)[:MAX_BLOCK_CHARS], "\n".join(priv_parts)[:MAX_BLOCK_CHARS], new_hashes


# ---------------------------------------------------------------------- 直接命令ハブ（決定論ショートカット + LLM 解析）

_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"')\]]+")
_REPO_IN_TEXT = re.compile(r"\b([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)\b")


def parse_command_fast(text: str) -> Optional[dict[str, Any]]:
    """API コスト 0 円で確実に解釈できる定型命令のショートカット。自由文は None（LLM へ）。"""
    s = " ".join(str(text or "").split()).strip()
    if not s:
        return {"action": "reply", "reply": "何か命令してね！"}
    low = s.lower()
    if low in ("crawl", "巡回", "見回り", "いま巡回", "いま巡回して", "見回って"):
        return {"action": "crawl"}
    m = re.match(r"^(?:付箋|タスク|sticky)\s*[:： ]\s*(.+)$", s, re.I)
    if m:
        return {"action": "sticky_add", "text": m.group(1).strip()}
    m = re.match(r"^(?:完了|付箋完了|付箋消し|done)\s*[:： ]\s*(.+)$", s, re.I)
    if m:
        return {"action": "sticky_done", "target": m.group(1).strip()}
    m = re.match(r"^(?:リポ追加|repo追加|github追加|add\s+repo)\s*[:： ]?\s*(.+)$", s, re.I)
    if m:
        rm = _REPO_IN_TEXT.search(m.group(1))
        if rm:
            return {"action": "add_repo", "repo": rm.group(1)}
    m = re.match(r"^(?:巡回(?:URL)?追加|URL追加|add\s+url)\s*[:： ]?\s*(.+)$", s, re.I)
    if m:
        um = _URL_IN_TEXT.search(m.group(1))
        if um:
            priv = any(k in s for k in ("ログイン", "非公開", "private"))
            return {"action": "add_url", "url": um.group(0), "private": priv}
    m = re.match(r"^(?:調べて|調査|検索|research)\s*[:： ]?\s*(.+)$", s, re.I)
    if m:
        rest = m.group(1).strip()
        um = _URL_IN_TEXT.search(rest)
        return {"action": "research", "query": rest, "url": um.group(0) if um else ""}
    if s.endswith(("調べて", "調べてきて", "を調査して", "検索して")):
        um = _URL_IN_TEXT.search(s)
        return {"action": "research", "query": s, "url": um.group(0) if um else ""}
    m = re.match(r"^(?:画面追加|監視追加|ウィンドウ追加|add\s+screen)\s*[:： ]?\s*(.+)$", s, re.I)
    if m:
        return {"action": "add_screen", "title": m.group(1).strip()}
    m = re.match(r"^(?:動画|連射|録画|画面動画|burst)\s*[:： ]\s*(.+)$", s, re.I)
    if m:
        return {"action": "screen_watch", "title": m.group(1).strip(), "mode": "burst"}
    m = re.match(r"^(?:画面|スクショ|撮って|ウォッチ|watch)\s*[:： ]\s*(.+)$", s, re.I)
    if m:
        return {"action": "screen_watch", "title": m.group(1).strip(), "mode": "still"}
    return None


def parse_command_json(raw: str) -> dict[str, Any]:
    s = (raw or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", s, re.S)
    if fence:
        s = fence.group(1).strip()
    start, end = s.find("{"), s.rfind("}")
    if start < 0 or end <= start:
        return {"action": "reply", "reply": s[:160] or "了解！", "report": LINES["done"]}
    data = json.loads(s[start : end + 1])
    if not isinstance(data, dict):
        return {"action": "reply", "reply": "うまく読めなかった…"}
    return data



# ---------------------------------------------------------------------- GamersEYE 画面見守り（API 0円ローカル撮影）

SCREEN_SUBDIR = "images/sabbath_watch"
SCREEN_MAX_BYTES = 4_800_000
SCREEN_MAX_KEEP = 30

_GAMERSEYE_CAPTURE_SCRIPT = """
import hashlib, json, sys
from io import BytesIO
from pathlib import Path

cfg = json.loads(sys.argv[1])
skill_dir = Path(cfg["skill_dir"])
core_dir = skill_dir / "gamerseye_core"
for d in (str(skill_dir), str(core_dir)):
    if d not in sys.path:
        sys.path.insert(0, d)

from gamerseye_core.runner import ComputerUseRunner
from PIL import Image

def _shrink(img, scale):
    w = max(64, int(img.width * scale))
    h = max(64, int(img.height * scale))
    return img.resize((w, h), Image.Resampling.LANCZOS)

def _hash_img(img):
    g = img.convert("L").resize((64, 64), Image.Resampling.BILINEAR)
    quant = bytes(p >> 4 for p in g.tobytes())
    return hashlib.sha256(quant).hexdigest()[:16]

runner = ComputerUseRunner(title_regex=cfg.get("title") or None, pid=cfg.get("pid"))
try:
    st = runner.get_status()
    out_path = Path(cfg["out_path"])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    mode = cfg.get("mode") or "still"
    max_bytes = int(cfg.get("max_bytes") or 4_800_000)

    if mode == "burst":
        fps = max(1, min(15, int(cfg.get("fps") or 5)))
        dur = max(0.3, min(5.0, float(cfg.get("duration") or 1.0)))
        frames = runner.vision.capture_burst(duration=dur, fps=fps, mode="full")
        if not frames:
            raise RuntimeError("no frames captured")
        raw = runner.vision.build_animated_bytes(frames, fps=fps, format="WEBP")
        for scale in (0.75, 0.55):
            if len(raw) <= max_bytes:
                break
            frames = [_shrink(f, scale) for f in frames]
            raw = runner.vision.build_animated_bytes(frames, fps=fps, format="WEBP")
        out_path.write_bytes(raw)
        ref = frames[-1]
        w, h = ref.width, ref.height
    else:
        img = runner.vision.capture(ensure_foreground=False)
        ref = img
        for scale in (1.0, 0.75, 0.55):
            cur = img if scale == 1.0 else _shrink(img, scale)
            buf = BytesIO()
            cur.save(buf, format="PNG", optimize=True)
            raw = buf.getvalue()
            if len(raw) <= max_bytes or scale == 0.55:
                out_path.write_bytes(raw)
                w, h = cur.width, cur.height
                break

    print(json.dumps({
        "ok": True,
        "title": st.get("title") or cfg.get("title") or "",
        "pid": st.get("pid"),
        "width": w,
        "height": h,
        "bytes": len(raw),
        "hash": _hash_img(ref),
    }, ensure_ascii=False))
finally:
    runner.close()
"""


def _safe_slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name or "").strip()).strip("._-")
    return (s or "window")[:32]


def screen_entries_from_settings(entries: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in entries or []:
        if isinstance(item, str):
            t = item.strip()
            pid = None
        elif isinstance(item, dict):
            t = str(item.get("title") or "").strip()
            pid = int(item["pid"]) if item.get("pid") is not None else None
        else:
            continue
        if not t or t in seen:
            continue
        seen.add(t)
        out.append({"title": t, "pid": pid})
    return out


def resolve_gamerseye(workspace: Optional[Path] = None, cfg: Optional[dict[str, Any]] = None) -> tuple[str, Path]:
    """GamersEYE の Python 実行ファイルとスキルディレクトリ（gamerseye_core を含む親）を解決する。"""
    c = cfg if isinstance(cfg, dict) else {}
    py_cand = [
        str(c.get("python") or "").strip(),
        r"D:\work\venvs\gamerseye\Scripts\python.exe",
        sys.executable,
    ]
    py_exe = ""
    for item in py_cand:
        if item and Path(item).is_file():
            py_exe = item
            break
    if not py_exe:
        py_exe = sys.executable

    dir_cand = [
        str(c.get("dir") or "").strip(),
        str(Path(workspace) / "gamerseye") if workspace else "",
        r"D:\.claude\skills\gamerseye",
        str(Path.home() / ".claude" / "skills" / "gamerseye"),
    ]
    skill_dir: Optional[Path] = None
    for item in dir_cand:
        if not item:
            continue
        d = Path(item)
        if (d / "gamerseye_core" / "runner.py").is_file():
            skill_dir = d
            break
    if skill_dir is None:
        raise FileNotFoundError("GamersEYE (gamerseye_core) が見つからないよ")
    return py_exe, skill_dir


def _cleanup_old_watches(watch_dir: Path, max_keep: int = SCREEN_MAX_KEEP) -> None:
    if max_keep <= 0 or not watch_dir.is_dir():
        return
    files = sorted(
        (p for p in watch_dir.iterdir() if p.is_file() and p.suffix.lower() in (".png", ".webp", ".gif")),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old in files[max_keep:]:
        try:
            old.unlink()
        except OSError:
            pass


def capture_window(
    workspace: Path,
    title: str,
    *,
    mode: str = "still",
    fps: int = 5,
    duration: float = 1.0,
    pid: Optional[int] = None,
    gamerseye_cfg: Optional[dict[str, Any]] = None,
    max_keep: int = SCREEN_MAX_KEEP,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """API コスト 0 円で GamersEYE を使い、指定ウィンドウをワークスペース内へ保存する。"""
    t = str(title or "").strip()
    if not t and pid is None:
        raise ValueError("ウィンドウ名（title）か pid を指定してね")
    m = "burst" if str(mode or "").strip().lower() == "burst" else "still"
    py_exe, skill_dir = resolve_gamerseye(workspace, gamerseye_cfg)
    ws_root = Path(workspace).resolve()
    watch_dir = ws_root / SCREEN_SUBDIR
    watch_dir.mkdir(parents=True, exist_ok=True)
    ts = now or time.time()
    stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(ts))
    ext = "webp" if m == "burst" else "png"
    out_file = watch_dir / f"{_safe_slug(t or f'pid{pid}')}_{stamp}_{uuid.uuid4().hex[:4]}.{ext}"

    payload = {
        "skill_dir": str(skill_dir),
        "title": t,
        "pid": pid,
        "mode": m,
        "fps": int(fps or 5),
        "duration": float(duration or 1.0),
        "out_path": str(out_file),
        "max_bytes": SCREEN_MAX_BYTES,
    }
    env = dict(os.environ)
    d_tmp = Path(r"D:\work\tmp")
    if d_tmp.is_dir():
        env.setdefault("TEMP", str(d_tmp))
        env.setdefault("TMP", str(d_tmp))
    kw: dict[str, Any] = {
        "env": env,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 30,
    }
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run([py_exe, "-c", _GAMERSEYE_CAPTURE_SCRIPT, json.dumps(payload, ensure_ascii=False)], **kw)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip().splitlines()
        msg = err[-1] if err else f"exit={proc.returncode}"
        raise RuntimeError(f"GamersEYE 撮影失敗: {msg[:240]}")

    lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    if not lines:
        raise RuntimeError("GamersEYE から応答が返らなかった")
    info = json.loads(lines[-1])
    if not info.get("ok") or not out_file.is_file():
        raise RuntimeError("GamersEYE の画像保存に失敗した")

    _cleanup_old_watches(watch_dir, max_keep=max_keep)
    rel = out_file.relative_to(ws_root).as_posix()
    return {
        "ok": True,
        "path": rel,
        "abs_path": str(out_file),
        "title": str(info.get("title") or t),
        "pid": info.get("pid"),
        "width": int(info.get("width") or 0),
        "height": int(info.get("height") or 0),
        "bytes": int(info.get("bytes") or out_file.stat().st_size),
        "hash": str(info.get("hash") or ""),
        "mode": m,
    }
