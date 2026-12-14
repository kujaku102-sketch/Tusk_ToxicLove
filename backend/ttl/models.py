"""API で使えるモデルの一覧（キャラの Chat / Work を選ぶ画面用）。

* Gemini は google-genai の models.list（generateContent が使えるものだけ）、Claude は anthropic の models.list。
* 取れなかった API は M750 を残して空の一覧と理由を返す（画面は今のモデルと手入力で選べる）。
* 取れた一覧は 10 分だけ覚えておく（refresh=True で取り直す）。
"""

from __future__ import annotations

import os
import time
from typing import Any, Callable, Optional

from . import errors

CACHE_SEC = 600
# 会話に使わないモデル（埋め込み・画像・音声だけ・古い世代など）は外す
_SKIP = ("embedding", "embed", "aqa", "imagen", "veo", "tts", "native-audio", "image-generation", "learnlm",
         "gemini-1.0", "gemini-1.5", "gemma", "-image", "banana", "deep-research")

_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def _gemini() -> list[str]:
    from google import genai

    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY_not_set")
    client = genai.Client(api_key=key)  # 一覧を読み切るまで持っておく（先に捨てると閉じられる）
    out = []
    for m in client.models.list():
        actions = getattr(m, "supported_actions", None) or []
        if actions and "generateContent" not in actions:
            continue
        name = str(getattr(m, "name", "") or "").removeprefix("models/")
        if name and not any(s in name for s in _SKIP):
            out.append(name)
    return out


def _anthropic() -> list[str]:
    import anthropic

    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise RuntimeError("ANTHROPIC_API_KEY_not_set")
    return [m.id for m in anthropic.Anthropic().models.list(limit=100)]


def _openai_compat(options: Optional[dict[str, Any]] = None) -> list[str]:
    from .adapters import openai_compat

    return openai_compat.fetch_models(options)


def _deepseek(options: Optional[dict[str, Any]] = None) -> list[str]:
    from .adapters import deepseek

    return deepseek.fetch_models(options)


FETCHERS: dict[str, Callable[[], list[str]]] = {
    "gemini": _gemini,
    "anthropic": _anthropic,
    "deepseek": _deepseek,
    "openai_compat": _openai_compat,
}


def _order(ids: list[str]) -> list[str]:
    """新しそうなものが上。名前の降順（版の数字が大きい方が先）で、-latest や日付つきの重複はそのまま残す。"""
    return sorted(dict.fromkeys(ids), reverse=True)


def list_models(adapters: list[str], *, refresh: bool = False,
                fetchers: Optional[dict[str, Callable[[], list[str]]]] = None,
                openai_options: Optional[dict[str, Any]] = None,
                deepseek_options: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """{adapter: {"models": [...], "error": 理由 or None}}。知らないアダプタ（mock など）は出さない。"""
    if fetchers is None:
        fetchers = dict(FETCHERS)
        if openai_options is not None:
            fetchers["openai_compat"] = lambda opts=openai_options: _openai_compat(opts)
        if deepseek_options is not None:
            fetchers["deepseek"] = lambda opts=deepseek_options: _deepseek(opts)
    now = time.time()
    out: dict[str, Any] = {}
    for a in adapters:
        if a not in fetchers:
            continue
        hit = _cache.get(a)
        if hit and not refresh and now - hit[0] < CACHE_SEC:
            out[a] = hit[1]
            continue
        try:
            res = {"models": _order(fetchers[a]()), "error": None}
            _cache[a] = (now, res)  # 取れた時だけ覚える（キーを入れた直後に取り直せるように）
        except Exception as exc:  # キーが無い・通信できない・SDK が無い
            reason = str(exc)[:200] or type(exc).__name__
            errors.minor("M750", "models", "list", a, reason)
            res = {"models": [], "error": reason}
        out[a] = res
    return out


def clear_cache() -> None:
    _cache.clear()
