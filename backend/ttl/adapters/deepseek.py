"""DeepSeek API アダプタ（OpenAI 互換コアの薄いラッパー）。

* API キーは環境変数 DEEPSEEK_API_KEY だけ [A8]（`ttl setup` / 設定画面で保存）。
* 既定のエンドポイントは https://api.deepseek.com/v1（settings.json の adapters.deepseek.base_url
  または環境変数 TTL_DEEPSEEK_BASE_URL で上書き可能）。
* openai_compat と並存するため、ローカル LLM（Ollama / LM Studio）や OpenRouter と同時に使える。
* ContextAssembler（Layer A 固定のプレフィックスキャッシュ）、prompt_cache_hit_tokens、
  deepseek-reasoner の reasoning_content（思考ログ＋同一ターン内ツール往復保持）に対応。
"""

from __future__ import annotations

import os
from dataclasses import replace
from typing import Any, Optional

from . import SessionSpec
from . import openai_compat

DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_API_KEY_ENV = "DEEPSEEK_API_KEY"
DEFAULT_MODEL = "deepseek-chat"
DEFAULT_CONTEXT_LIMIT = 128_000


def merge_options(options: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    opts = dict(options or {})
    opts.setdefault("preset", "deepseek")
    if not opts.get("base_url"):
        opts["base_url"] = os.environ.get("TTL_DEEPSEEK_BASE_URL") or DEFAULT_BASE_URL
    if "api_key_env" not in opts or not opts.get("api_key_env"):
        opts["api_key_env"] = DEFAULT_API_KEY_ENV
    opts.setdefault("context_limit", DEFAULT_CONTEXT_LIMIT)
    return opts


def fetch_models(options: Optional[dict[str, Any]] = None, *, timeout: float = 10.0) -> list[str]:
    return openai_compat.fetch_models(merge_options(options), timeout=timeout)


class DeepSeekAdapter:
    adapter_id = "deepseek"
    hears_audio = False

    def open_session(self, spec: SessionSpec) -> openai_compat.OpenAICompatSession:
        merged = replace(spec, options=merge_options(spec.options))
        return openai_compat.OpenAICompatSession(
            merged,
            adapter_id="deepseek",
            default_model=DEFAULT_MODEL,
        )


def create_adapter() -> DeepSeekAdapter:
    return DeepSeekAdapter()
