"""web_search / web_fetch の中身（docs/spec/02 §5）。Tools から呼ばれた時だけ読み込む。

web_fetch：http(s) のページを読んでテキストにする。ローカル・社内向けのアドレスは読まない
（カーネル自身の 127.0.0.1 の API を外から叩かせないため）。
web_search：検索は各社の検索付きモデルに頼む。Gemini（Google 検索）か Claude（web_search）。
"""

from __future__ import annotations

import html
import ipaddress
import os
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any, Callable, Optional

from . import errors

MAX_FETCH_BYTES = 2_000_000
MAX_FETCH_CHARS = 20_000
USER_AGENT = "Mozilla/5.0 (compatible; ttl-core/1.1)"


class WebError(Exception):
    pass


# ---------------------------------------------------------------------- web_fetch

Resolver = Callable[[str], list[str]]


def _resolve(host: str) -> list[str]:
    return sorted({info[4][0] for info in socket.getaddrinfo(host, None)})


def _blocked_ip(ip: str) -> bool:
    addr = ipaddress.ip_address(ip.split("%")[0])
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return (addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast
            or addr.is_reserved or addr.is_unspecified)


def check_url(url: str, resolver: Resolver = _resolve) -> str:
    """読んでいい URL か確かめる。だめなら WebError。"""
    parts = urllib.parse.urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise WebError("http:// か https:// の URL だけ読める")
    host = parts.hostname
    if host.lower() in ("localhost",) or host.lower().endswith((".localhost", ".local", ".internal")):
        errors.minor("M700", "tools", "web_fetch", host, "local_host")
        raise WebError("ローカルのアドレスは読まない")
    try:
        ips = [host] if _is_ip(host) else resolver(host)
    except (socket.gaierror, OSError) as exc:
        # プロキシ経由の環境では手元で名前が引けないことがある。名前の解決はプロキシに任せる
        if urllib.request.getproxies().get(parts.scheme):
            return url.strip()
        raise WebError(f"ホストが見つからない: {host}") from exc
    if not ips or any(_blocked_ip(ip) for ip in ips):
        errors.minor("M700", "tools", "web_fetch", host, "private_address")
        raise WebError("ローカル・社内向けのアドレスは読まない")
    return url.strip()


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head", "template"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "pre"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skip = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag == "title":
            self._in_title = True
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        if not self.skip:
            self.out.append(data)


def html_to_text(body: str) -> tuple[str, str]:
    p = _Text()
    p.feed(body)
    text = "".join(p.out)
    text = re.sub(r"[ \t　]+", " ", text)
    text = re.sub(r"\s*\n\s*", "\n", text)
    return html.unescape(p.title.strip()), text.strip()


class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, resolver: Resolver):
        self.resolver = resolver

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: N802 (urllib の名前)
        check_url(newurl, self.resolver)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str, *, max_chars: int = MAX_FETCH_CHARS, timeout: float = 20.0,
          resolver: Resolver = _resolve, opener: Optional[Any] = None) -> str:
    url = check_url(url, resolver)
    opener = opener or urllib.request.build_opener(_CheckedRedirect(resolver))
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,text/plain,*/*"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            ctype = resp.headers.get("Content-Type", "")
            raw = resp.read(MAX_FETCH_BYTES + 1)
            final = resp.geturl()
    except urllib.error.HTTPError as exc:
        raise WebError(f"HTTP {exc.code}: {url}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise WebError(f"読めなかった: {getattr(exc, 'reason', exc)}") from exc
    if not any(t in ctype for t in ("text/", "json", "xml")) and ctype:
        raise WebError(f"テキストじゃない（{ctype.split(';')[0]}）。画像なら保存して view_image で")
    m = re.search(r"charset=([\w-]+)", ctype)
    body = raw[:MAX_FETCH_BYTES].decode(m.group(1) if m else "utf-8", errors="replace")
    title, text = html_to_text(body) if "html" in ctype or body.lstrip().startswith("<") else ("", body)
    head = f"{title}\n{final}\n\n" if title else f"{final}\n\n"
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n…（{len(text) - max_chars} 文字省略）"
    return head + text


# ---------------------------------------------------------------------- web_search

SEARCH_PROMPT = ("次のことをウェブで調べて、分かったことを日本語で短くまとめて。"
                 "出典の URL を最後に箇条書きで付けて。\n\n調べること：{query}")


def pick_backend(setting: str) -> Optional[str]:
    if setting in ("gemini", "anthropic"):
        return setting
    if setting == "off":
        return None
    if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        return "gemini"
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    return None


async def search(query: str, *, backend: str, model: Optional[str] = None) -> str:
    query = query.strip()
    if not query:
        raise WebError("調べることが空")
    chosen = pick_backend(backend)
    if chosen is None:
        errors.minor("M701", "tools", "web_search", backend, "no_backend_key")
        raise WebError("検索に使える API キーが無い（Gemini か Claude のキーを ttl setup で入れて）")
    try:
        if chosen == "gemini":
            return await _search_gemini(query, model or "gemini-3.5-flash-lite")
        return await _search_anthropic(query, model or "claude-opus-5-5")
    except WebError:
        raise
    except Exception as exc:  # 各社 SDK の例外はここでまとめて「検索できなかった」にする
        errors.minor("M701", "tools", "web_search", chosen, repr(exc)[:200])
        raise WebError(f"検索できなかった（{chosen}）: {type(exc).__name__}") from exc


async def _search_gemini(query: str, model: str) -> str:
    from google import genai
    from google.genai import types

    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    client = genai.Client(api_key=key)
    resp = await client.aio.models.generate_content(
        model=model,
        contents=SEARCH_PROMPT.format(query=query),
        config=types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())]),
    )
    text = (resp.text or "").strip()
    sources: list[str] = []
    for cand in resp.candidates or []:
        meta = getattr(cand, "grounding_metadata", None)
        for chunk in getattr(meta, "grounding_chunks", None) or []:
            web = getattr(chunk, "web", None)
            if web and getattr(web, "uri", None):
                sources.append(f"- {getattr(web, 'title', '') or ''} {web.uri}".strip())
    return _join(text, sources)


async def _search_anthropic(query: str, model: str) -> str:
    import anthropic

    client = anthropic.AsyncAnthropic()
    messages: list[dict[str, Any]] = [{"role": "user", "content": SEARCH_PROMPT.format(query=query)}]
    tools = [{"type": "web_search_20260209", "name": "web_search", "max_uses": 5}]
    texts: list[str] = []
    sources: list[str] = []
    for _ in range(3):  # pause_turn が来たら続きを頼む
        resp = await client.beta.messages.create(
            model=model, max_tokens=8000, messages=messages, tools=tools,
            output_config={"effort": "low"},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        )
        if resp.stop_reason == "refusal":
            raise WebError("検索を断られた")
        for block in resp.content:
            if block.type == "text":
                texts.append(block.text)
            elif block.type == "web_search_tool_result" and isinstance(block.content, list):
                for r in block.content:
                    if getattr(r, "url", None):
                        sources.append(f"- {getattr(r, 'title', '') or ''} {r.url}".strip())
        if resp.stop_reason != "pause_turn":
            break
        messages.append({"role": "assistant", "content": resp.content})
    return _join("".join(texts).strip(), sources)


def _join(text: str, sources: list[str]) -> str:
    seen: list[str] = []
    for s in sources:
        if s not in seen:
            seen.append(s)
    out = text or "（まとめが返ってこなかった）"
    if seen:
        out += "\n\n出典：\n" + "\n".join(seen[:10])
    return out

