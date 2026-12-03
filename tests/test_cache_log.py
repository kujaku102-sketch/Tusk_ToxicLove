"""文脈キャッシュの効き目ログ（runtime/cache.jsonl と ttl cache）。"""

import pytest

from ttl import usage_log


def rows(paths):
    return usage_log.read(paths.cache_log)


def _client(chat_scripts, cache_tokens=5000, fail=False):
    from google.genai import types

    class Cache:
        name = "cachedContents/abc"
        usage_metadata = types.CachedContentUsageMetadata(total_token_count=cache_tokens)

    class Caches:
        async def create(self, model, config):
            if fail:
                raise RuntimeError("404 Not Found")
            return Cache()

    class Models:
        async def generate_content_stream(self, *, model, contents, config=None):
            chunks = chat_scripts.pop(0)

            async def gen():
                for c in chunks:
                    yield c
            return gen()

    class Aio:
        caches = Caches()
        models = Models()

    class Client:
        aio = Aio()

    return Client()


def _resp(text, prompt, cached, out=7):
    from google.genai import types

    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=[types.Part(text=text)]))],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=prompt, cached_content_token_count=cached,
            candidates_token_count=out, total_token_count=prompt + out),
    )


async def test_gemini_logs_create_reuse_and_cached_tokens(kernel):
    pytest.importorskip("google.genai")
    from ttl.adapters import SessionSpec, gemini

    gemini._CACHES.clear()
    gemini._CACHE_FAILED.clear()
    spec = SessionSpec(model="gemini-z", system_context="PERSONA\n\n---\n\nSTATE", cache_prefix="PERSONA",
                       cache_key="iroha:chat", options={"context_cache": True})
    s = gemini.GeminiSession(_client([[_resp("やっほ", 6000, 5000)]]), spec)
    [d async for d in s.send("hi", [])]
    s2 = gemini.GeminiSession(_client([[_resp("また", 6100, 5000)]]), spec)
    [d async for d in s2.send("hi", [])]

    got = [(r["event"], r.get("cached")) for r in rows(kernel.paths)]
    assert got == [("create", None), ("usage", 5000), ("reuse", None), ("usage", 5000)]
    create = rows(kernel.paths)[0]
    assert create["who"] == "iroha:chat" and create["tokens"] == 5000 and create["name"] == "cachedContents/abc"
    usage = rows(kernel.paths)[1]
    assert usage["cache"] == "cachedContents/abc" and usage["prompt"] == 6000 and usage["output"] == 7
    assert "明示" in usage_log.line(usage) and "83%" in usage_log.line(usage)
    summ = usage_log.summary(rows(kernel.paths))
    assert len(summ) == 1 and "応答 2 回" in summ[0] and "作成 1 / 使い回し 1 / 失敗 0" in summ[0]


async def test_gemini_logs_fail_and_implicit_hit(kernel):
    pytest.importorskip("google.genai")
    from ttl.adapters import SessionSpec, gemini

    gemini._CACHES.clear()
    gemini._CACHE_FAILED.clear()
    spec = SessionSpec(model="gemini-w", system_context="PERSONA\n\n---\n\nSTATE", cache_prefix="PERSONA",
                       cache_key="iroha:chat", options={"context_cache": True})
    s = gemini.GeminiSession(_client([[_resp("a", 22000, 0)], [_resp("b", 22100, 20000)]], fail=True), spec)
    [d async for d in s.send("hi", [])]
    [d async for d in s.send("again", [])]
    evs = rows(kernel.paths)
    assert [r["event"] for r in evs] == ["fail", "usage", "usage"]
    assert "cache" not in evs[2] and "暗黙" in usage_log.line(evs[2])
    assert "なし" in usage_log.line(evs[1])


def test_cli_cache_prints_summary_and_lines(paths, capsys):
    from ttl import cli

    usage_log.configure(paths.cache_log)
    usage_log.record("create", who="iroha:chat", model="m", name="cachedContents/x", tokens=4096, ttl_sec=3600, ms=300)
    usage_log.record("usage", who="iroha:chat", model="m", cache="cachedContents/x", prompt=5000, cached=4096, output=20)
    assert cli.main(["cache", "-n", "5"]) == 0
    out = capsys.readouterr().out
    assert "応答 1 回（キャッシュ効いた 1 回、うち明示 1 回）" in out
    assert "キャッシュ作成 cachedContents/x  4,096 トークン" in out
    assert "入力 5,000 のうちキャッシュ 4,096 (81%) 明示" in out
    assert cli.main(["cache", "--clear"]) == 0 and not paths.cache_log.exists()
    capsys.readouterr()
    assert cli.main(["cache"]) == 0 and "まだ記録なし" in capsys.readouterr().out
    usage_log.configure(None)


async def test_gemini_cache_disabled_and_persisted_unsupported_model(kernel, tmp_path):
    """cache_disabled_models と 404 永続学習により、非対応モデルで M602 を繰り返さない。"""
    pytest.importorskip("google.genai")
    from ttl.adapters import SessionSpec, gemini

    gemini._CACHES.clear()
    gemini._CACHE_FAILED.clear()
    caps = tmp_path / "gemini_cache_unsupported.json"

    # 1) cache_disabled_models に含まれるモデルは最初からキャッシュ作成を呼ばない
    spec_dis = SessionSpec(
        model="gemini-no-cache", system_context="PERSONA", cache_prefix="PERSONA",
        cache_key="iroha:work", options={"context_cache": True, "cache_disabled_models": ["gemini-no-cache"]},
    )
    s_dis = gemini.GeminiSession(_client([[_resp("ok", 100, 0)]], fail=True), spec_dis)
    [d async for d in s_dis.send("hi", [])]
    assert not any(r["event"] == "fail" for r in rows(kernel.paths))

    # 2) 初回 404 を食らったモデルは caps ファイルに永続化され、再起動相当の別セッションでも再試行しない
    spec_404 = SessionSpec(
        model="gemini-4-hydrogen", system_context="PERSONA", cache_prefix="PERSONA",
        cache_key="iroha:work", options={"context_cache": True, "cache_caps_path": str(caps)},
    )
    s1 = gemini.GeminiSession(_client([[_resp("a", 100, 0)]], fail=True), spec_404)
    [d async for d in s1.send("hi", [])]
    assert caps.is_file() and gemini._is_cache_unsupported("gemini-4-hydrogen", caps)

    # メモリ上の _CACHE_FAILED を空にして再起動を模擬
    gemini._CACHE_FAILED.clear()
    before_fails = sum(1 for r in rows(kernel.paths) if r["event"] == "fail")
    s2 = gemini.GeminiSession(_client([[_resp("b", 100, 0)]], fail=True), spec_404)
    [d async for d in s2.send("hi again", [])]
    after_fails = sum(1 for r in rows(kernel.paths) if r["event"] == "fail")
    assert after_fails == before_fails
    assert any(r["event"] == "skip" and r.get("reason") == "キャッシュ非対応モデル" for r in rows(kernel.paths))
