"""12/03 穴掘り監査の回帰テスト：蒸留 F621・かばねイベント永続化(PR#54)・Gemini思考(PR#60)・サバス401フォールバック・`/`分割。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from google.genai import errors as gerr

from ttl import characters as chars_mod
from ttl import distill, errors, memory, surface, usage_log
from ttl.adapters import SessionSpec, mock
from ttl.adapters.gemini import GeminiSession
from ttl.kernel import Kernel
from ttl.paths import Paths
from ttl.settings import Settings


async def _aiter(items):
    for x in items:
        yield x


# ---------------------------------------------------------------- 1. 蒸留 F621 対策


def test_distill_parse_json_repairs_unescaped_quotes_and_newlines() -> None:
    """日記本文中に未エスケープのダブルクォートや生改行が混ざっても F621 にならず救済できる。"""
    broken = (
        '{"diary": "## 12/03\\n彼が "また来る" と言った。\n少しだけ嬉しかった。", '
        '"current_focus": "# 今\\n静かに読書中", "affection_delta": 0.02}'
    )
    data = distill._parse_json(broken)
    assert '彼が "また来る" と言った。' in data["diary"]
    assert "少しだけ嬉しかった。" in data["diary"]
    assert data["current_focus"].startswith("# 今")


def test_distill_retries_once_on_completely_corrupt_json_and_sets_json_mime(kernel: Kernel, paths: Paths) -> None:
    """1回目が完全に壊れた出力でもリトライで成功し、options に response_mime_type が入る。"""
    char = kernel.registry.get("nanakiba_iroha")
    assert char is not None

    async def make_chat():
        mock.SCRIPT[:] = ["うん、覚えたよ"]
        await kernel.post("dm:nanakiba_iroha", "テスト会話")
        await kernel.wait("dm:nanakiba_iroha")

    asyncio.run(make_chat())

    seen_specs: list[SessionSpec] = []
    mock_adapter = kernel.adapters.get("mock")
    orig_open = mock_adapter.open_session

    def spy_open(spec: SessionSpec):
        seen_specs.append(spec)
        return orig_open(spec)

    mock_adapter.open_session = spy_open  # type: ignore[method-assign]
    mock.SCRIPT[:] = [
        "すみません、JSONではなく普通の文章を返してしまいました",
        json.dumps({"diary": "リトライで無事蒸留できた。", "current_focus": "# 今\nOK"}, ensure_ascii=False),
    ]
    res = asyncio.run(distill.distill(kernel, char, "dm:nanakiba_iroha"))
    assert res is not None and res.is_file()
    assert "リトライで無事蒸留できた。" in res.read_text(encoding="utf-8")
    assert len(seen_specs) == 2
    assert seen_specs[0].options.get("response_mime_type") == "application/json"


# ---------------------------------------------------------------- 2. かばねイベント永続化 ＆ PR #54


def test_kabane_event_chain_persists_through_kernel_merge_event_state(paths: Paths) -> None:
    """Kernel 経由で apology_senpai -> phase1_ask_name -> private_mode_unlocked が途切れず永続化される。"""
    s = Settings(paths.settings_file)
    s.set("adapters.enabled", ["mock", "gemini"])
    s.set("characters.enabled", ["domeki_kabane"])
    s.set("extensions.enabled", ["kabane_events"])
    chars_mod.install_templates(paths.templates, paths.characters, ids=["domeki_kabane"])
    # kabane_events 拡張を配置
    ext_src = Path(__file__).resolve().parents[1] / "extensions" / "kabane_events"
    ext_dst = paths.extensions / "kabane_events"
    ext_dst.mkdir(parents=True, exist_ok=True)
    for fn in ("extension.json", "config.json", "main.py"):
        (ext_dst / fn).write_bytes((ext_src / fn).read_bytes())

    cjson = paths.characters / "domeki_kabane" / "character.json"
    meta = json.loads(cjson.read_text(encoding="utf-8"))
    meta["provider"]["adapter"] = "mock"
    cjson.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    k = Kernel(paths, s)
    kabane = k.registry.get("domeki_kabane")
    assert kabane is not None

    # 好感度 0.35 で開始：1ターン目で apology_senpai、2ターン目で phase1_ask_name、3ターン目で「私は文豪です」→ 文豪くん＆private解禁
    st = memory.load_state(kabane)
    st["affection"] = 0.35
    memory.save_state(kabane, st)

    async def run_turns():
        mock.SCRIPT[:] = ["……キミ、って言ってごめん。センパイ。"]
        await k.post("dm:domeki_kabane", "よろしく")
        await k.wait("dm:domeki_kabane")
        st1 = memory.load_state(kabane)
        assert st1["address_stage"] == "senpai"
        assert st1["events_completed"]["apology_senpai"] is True

        mock.SCRIPT[:] = ["……あの。名前、なんて呼べばいい。"]
        await k.post("dm:domeki_kabane", "今日も静かだね")
        await k.wait("dm:domeki_kabane")
        st2 = memory.load_state(kabane)
        assert st2["pending_event"]["id"] == "phase1_ask_name"

        # 緊急作業が割り込んだら pending_event を消費せず先送りする（PR #54）
        mock.SCRIPT[:] = ["……そこ、型がずれてる。"]
        await k.post("dm:domeki_kabane", "pytest のエラー見て")
        await k.wait("dm:domeki_kabane")
        st_defer = memory.load_state(kabane)
        assert st_defer["pending_event"]["id"] == "phase1_ask_name"

        # 「私は文豪です」から「私は文豪」ではなく「文豪」だけを抽出して private_mode_unlocked=True にする（PR #54）
        mock.SCRIPT[:] = ["……文豪くん。覚えた。"]
        await k.post("dm:domeki_kabane", "私は文豪です")
        await k.wait("dm:domeki_kabane")
        st3 = memory.load_state(kabane)
        assert st3["user_name"] == "文豪"
        assert st3["active_target_person"] == "文豪くん"
        assert st3["address_stage"] == "kun"
        assert st3["private_mode_unlocked"] is True
        assert st3["pending_event"] is None

    asyncio.run(run_turns())


def test_kabane_pr54_unzari_and_declined_name_cooldown() -> None:
    """『うんざり』の『うん』誤爆を防ぎ、名前拒否時はクールダウンが入って即再発火しない。"""
    import importlib.util

    ext_main = Path(__file__).resolve().parents[1] / "extensions" / "kabane_events" / "main.py"
    spec = importlib.util.spec_from_file_location("kabane_ext_test", ext_main)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    now = [1000.0]
    ext = mod.KabaneEventsExtension(now_fn=lambda: now[0])

    # 「長い話だとうんざりするかも」は YES 扱いにならず NO（保留＋クールダウン）になる
    res_unzari = ext.on_before_turn({
        "speaker": "domeki_kabane",
        "room_kind": "private",
        "user_messages": [{"text": "長い話だとうんざりするかも"}],
        "state": {
            "affection": 0.55,
            "events_cleared": ["apology_senpai", "phase1_ask_name"],
            "pending_event": {"id": "phase2_burst_permission", "phase": "ask", "turns": 0},
        },
    })
    assert not res_unzari.get("state_patch", {}).get("burst_unlocked")
    assert "burst_permission_retry_ts" in (res_unzari.get("state_patch", {}).get("event_cooldowns") or {})

    # 名前イベントで「いや」と断ったらクールダウンが記録され、次ターン（10秒後）には再発火しない
    res_no = ext.on_before_turn({
        "speaker": "domeki_kabane",
        "room_kind": "private",
        "user_messages": [{"text": "いや、秘密"}],
        "state": {
            "affection": 0.35,
            "events_cleared": ["apology_senpai"],
            "pending_event": {"id": "phase1_ask_name", "phase": "ask", "turns": 0},
        },
    })
    cd = res_no["state_patch"]["event_cooldowns"]["ask_name_retry_ts"]
    assert cd == 1000.0
    now[0] = 1010.0
    res_next = ext.on_before_turn({
        "speaker": "domeki_kabane",
        "room_kind": "private",
        "user_messages": [{"text": "雑談しよう"}],
        "state": {
            "affection": 0.35,
            "events_cleared": ["apology_senpai"],
            "event_cooldowns": {"ask_name_retry_ts": cd},
        },
    })
    assert res_next == {}


# ---------------------------------------------------------------- 3. PR #60 Gemini 思考リトライ破棄・トークン集計・ライブセッション


def test_gemini_discards_thoughts_from_failed_retry_and_counts_thought_tokens(tmp_path, monkeypatch) -> None:
    """ストリーム途中で 429 リトライした際、失敗試行の thought を捨て、成功時の thoughts トークンを output に加算する。"""
    real_sleep = asyncio.sleep
    monkeypatch.setattr("asyncio.sleep", lambda _s: real_sleep(0))
    usage_file = tmp_path / "cache.jsonl"
    usage_log.configure(usage_file)

    calls = 0

    class FakeModels:
        async def generate_content_stream(self, *, model, contents, config):
            nonlocal calls
            calls += 1
            if calls == 1:
                async def fail_gen():
                    yield SimpleNamespace(
                        usage_metadata=None,
                        candidates=[SimpleNamespace(content=SimpleNamespace(parts=[
                            SimpleNamespace(thought=True, text="失敗試行の思考ノイズ", function_call=None),
                        ]))],
                    )
                    raise gerr.APIError(429, {"error": {"message": "rate limit"}})
                return fail_gen()
            return _aiter([SimpleNamespace(
                usage_metadata=SimpleNamespace(
                    prompt_token_count=100,
                    cached_content_token_count=0,
                    thoughts_token_count=40,
                    candidates_token_count=20,
                    total_token_count=160,
                ),
                candidates=[SimpleNamespace(content=SimpleNamespace(parts=[
                    SimpleNamespace(thought=True, text="成功試行の思考", function_call=None),
                    SimpleNamespace(thought=False, text="最終回答", function_call=None),
                ]))],
            )])

    client = SimpleNamespace(aio=SimpleNamespace(models=FakeModels(), caches=SimpleNamespace()))
    sess = GeminiSession(client, SessionSpec(
        model="gemini-3.5-flash-lite",
        system_context="sys",
        cache_key="iroha:chat",
        options={"effort": "medium", "include_thoughts": True, "context_cache": False},
    ))

    async def collect():
        return [d async for d in sess.send("こんにちは", [])]

    deltas = asyncio.run(collect())
    assert [d.text for d in deltas if d.kind == "thought"] == ["成功試行の思考"]
    assert [d.text for d in deltas if d.kind == "text"] == ["最終回答"]
    logged = json.loads(usage_file.read_text(encoding="utf-8").splitlines()[-1])
    assert logged["thoughts"] == 40
    assert logged["output"] == 60  # candidates(20) + thoughts(40)


def test_live_session_updates_include_thoughts_when_corpus_log_toggled(kernel: Kernel) -> None:
    """ライブセッション作成後に settings で corpus_log.enabled を ON にすると即座に include_thoughts が有効化される。"""
    async def check():
        mock.SCRIPT[:] = ["最初の返答"]
        await kernel.post("dm:nanakiba_iroha", "テスト1")
        await kernel.wait("dm:nanakiba_iroha")
        live = kernel.sessions[("dm:nanakiba_iroha", "nanakiba_iroha", "chat")]
        assert not live.session.spec.options.get("include_thoughts")

        kernel.settings.set("corpus_log", {"enabled": True})
        mock.SCRIPT[:] = ["2回目の返答"]
        await kernel.post("dm:nanakiba_iroha", "テスト2")
        await kernel.wait("dm:nanakiba_iroha")
        assert live.session.spec.options.get("include_thoughts") is True

    asyncio.run(check())


# ---------------------------------------------------------------- 4 & 5. サバス 401 フォールバック・テンプレ更新・`/` 吹き出し分割


def test_sabbath_auto_falls_back_when_first_adapter_returns_f200(kernel: Kernel, monkeypatch) -> None:
    """neutral_hub が auto のとき anthropic が F600(401) で落ちたら自動で次候補アダプタへフォールバックする。"""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-invalid")
    monkeypatch.setenv("GEMINI_API_KEY", "gm-valid")
    kernel.settings.set("neutral_hub.adapter", "auto")

    class DeadAnthropic:
        id = "anthropic"

        def open_session(self, spec):
            raise errors.TTLError("F600", "adapter.anthropic", "send", "http_401")

    class FakeGemini:
        adapter_id = "gemini"

        def open_session(self, spec):
            return kernel.adapters.get("mock").open_session(spec)

    kernel.adapters.enabled = ["anthropic", "gemini", "mock"]
    kernel.adapters._loaded["anthropic"] = DeadAnthropic()  # type: ignore[assignment]
    kernel.adapters._loaded["gemini"] = FakeGemini()  # type: ignore[assignment]
    (kernel.hub.inbox / "memo.txt").write_text("新しい話題メモ", encoding="utf-8")
    mock.SCRIPT[:] = [json.dumps({
        "seeds": [{"source": "inbox", "topic": "テスト話題", "summary": "要約だよ", "tags": ["memo"]}],
        "report": "見回り完了！",
    }, ensure_ascii=False)]

    res = asyncio.run(kernel.hub_crawl(reason="manual"))
    assert len(res["added"]) == 1
    # 死んだ anthropic は記憶され、以降の hub_status でも gemini が選ばれる
    assert kernel.hub_status()["adapter"] == "gemini"


def test_refresh_from_template_updates_turn_meta_and_associative_routes(paths: Paths) -> None:
    """refresh_from_template が turn_meta と focus_cache/associative_routes.json も更新する。"""
    chars_mod.install_templates(paths.templates, paths.characters, ids=["domeki_kabane"])
    root = paths.characters / "domeki_kabane"
    cjson = root / "character.json"
    meta = json.loads(cjson.read_text(encoding="utf-8"))
    meta["turn_meta"] = {"enabled": True, "private_only_modes": ["old_only"]}
    cjson.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    routes = root / "focus_cache" / "associative_routes.json"
    routes.write_text('{"routes": []}\n', encoding="utf-8")

    res = chars_mod.refresh_from_template(paths.templates, paths.characters, "domeki_kabane")
    assert "character.json" in res["changed"]
    assert "focus_cache/associative_routes.json" in res["changed"]
    after_meta = json.loads(cjson.read_text(encoding="utf-8"))
    assert "shy_hesitate" in after_meta["turn_meta"]["private_only_modes"]


def test_surface_shaper_splits_slash_bubbles_cleanly() -> None:
    """split_reply=True のとき、行頭 `/ ` や句点後 ` / ` が素漏れせず吹き出し区切りになる。"""
    sh = surface.Shaper(
        room_id="dm:domeki_kabane",
        turn_id="t1",
        speaker="domeki_kabane",
        speaker_name="かばね",
        mode="quiet_fixture",
        modes={},
        split_reply=True,
    )
    recs = sh.feed("読めるけど……。ちょっと恥ずかしい。\n/ 勝手に隅っこまで読まないで。\n")
    recs += sh.finish()
    speeches = [r for r in recs if r["type"] == "speech"]
    joined = "".join(r["text"] for r in speeches)
    assert "/" not in joined
    assert any("勝手に隅っこまで読まないで" in r["text"] for r in speeches)
    assert speeches[-1]["bubble"] >= 1
