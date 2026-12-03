"""中立ハブとサバスちゃん（neutral_hub.py / kernel_mods/hub.py）。"""

import json
import random
import time

import pytest

from ttl import heartbeat as hb
from ttl import memory
from ttl import neutral_hub as nh
from ttl.adapters import mock


class Always(random.Random):
    def randint(self, a, b):
        return 1

    def random(self):
        return 0.0


def _use_mock(kernel):
    kernel.settings.set("neutral_hub.adapter", "mock")


def _reply(seeds, report="ｼｰﾄﾞ ﾂｸｯﾀﾖ！"):
    return json.dumps({"seeds": seeds, "report": report}, ensure_ascii=False)


# ---------------------------------------------------------------- 伏せる

def test_mask_hides_contacts_and_recipients():
    text = ("To: tasko@example.com\n"
            "@いろは 明日 090-1234-5678 に電話して、注文番号 1234567890 の件で "
            "https://shop.example.com/item/42?ref=abc&uid=99 を見たよ。連絡は me@example.org まで。〒123-4567")
    out = nh.mask(text)
    assert "example.com\n" not in out and "To:" not in out
    assert "me@example.org" not in out and "[メール]" in out
    assert "090-1234-5678" not in out and "[電話]" in out
    assert "1234567890" not in out and "[番号]" in out
    assert "@いろは" not in out and "[@相手]" in out
    assert "https://shop.example.com/item/42" in out and "ref=abc" not in out
    assert "123-4567" not in out


def test_mask_redacts_api_keys(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-THISISAVERYLONGSECRET")
    assert "THISISAVERYLONGSECRET" not in nh.mask("鍵は sk-ant-THISISAVERYLONGSECRET だよ")


# ---------------------------------------------------------------- 置き場

def test_store_add_dedup_pick_and_scope(tmp_path):
    store = nh.HubStore(tmp_path / "hub")
    store.ensure()
    cards = [{"source": "trend", "topic": "新作プリン発売", "summary": "コンビニで固めプリンが出た。", "tags": ["おやつ"]},
             {"source": "chat", "topic": "基板を探してた", "summary": "自作ゲーム機の基板を探していた。", "tags": []}]
    added = store.add(cards)
    assert [s["scope"] for s in added] == ["PUBLIC_SAFE", "PRIVATE_CORE"]
    assert store.add([{**cards[0], "topic": "新作プリン 発売！"}]) == []  # 見出しが同じものは足さない
    # 未解禁のキャラには PUBLIC_SAFE だけ
    for _ in range(5):
        assert store.pick("iroha", private_ok=False)["source"] == "trend"
    store.consume(added[0]["id"], "iroha")
    assert store.pick("iroha", private_ok=False) is None
    assert store.pick("iroha", private_ok=True)["source"] == "chat"
    assert store.pick("tasko", private_ok=False)["id"] == added[0]["id"]  # ほかのキャラはまだ使える
    assert store.remove(added[1]["id"]) and not store.remove("nope")


def test_parse_cards_trusts_code_not_model_for_source_and_masks():
    raw = "```json\n" + _reply([
        {"source": "trend", "topic": "ゲームニュース", "summary": "新作が出る。問い合わせは a@b.jp", "tags": ["ゲーム"]},
        {"source": "mail", "topic": "知らない出どころ", "summary": "捨てる"},
        {"source": "chat", "topic": "", "summary": "見出し無しは捨てる"},
    ], report="ｹﾞｰﾑﾆｭｰｽ ﾐﾃﾙﾖ…ﾅｶﾞｲﾅｶﾞｲﾅｶﾞｲ") + "\n```"
    cards, report = nh.parse_cards(raw, {"trend", "chat"}, 5)
    assert [c["topic"] for c in cards] == ["ゲームニュース"]
    assert "a@b.jp" not in cards[0]["summary"]
    assert len(report) <= nh.REPORT_LEN


def test_parse_feed_rss_and_atom():
    rss = b"""<?xml version="1.0"?><rss><channel><item><title>A</title><link>https://x/a</link>
      <description>&lt;p&gt;hello&lt;/p&gt;</description></item></channel></rss>"""
    atom = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>B</title><id>tag:b</id>
      <summary>world</summary><link href="https://x/b"/></entry></feed>"""
    a = nh.parse_feed(rss)
    b = nh.parse_feed(atom)
    assert a[0]["title"] == "A" and a[0]["summary"] == "hello" and a[0]["id"] == "https://x/a"
    assert b[0]["title"] == "B" and b[0]["id"] == "tag:b"
    assert nh.parse_feed(b"not xml") == []


def test_gather_trend_only_new_items():
    feed = b"<rss><channel>" + b"".join(
        f"<item><title>t{i}</title><guid>g{i}</guid></item>".encode() for i in range(8)) + b"</channel></rss>"
    body, seen = nh.gather_trend(["https://f"], {}, fetch=lambda u: feed)
    assert body.count("- t") == 5  # 初めてのフィードは5本だけ
    body2, seen2 = nh.gather_trend(["https://f"], seen, fetch=lambda u: feed)
    assert body2 == ""


def test_pick_adapter():
    assert nh.pick_adapter("auto", {"ANTHROPIC_API_KEY": "x", "GEMINI_API_KEY": "y"}) == "anthropic"
    assert nh.pick_adapter("auto", {"GEMINI_API_KEY": "y"}) == "gemini"
    assert nh.pick_adapter("auto", {}) is None
    assert nh.pick_adapter("off", {"ANTHROPIC_API_KEY": "x"}) is None


# ---------------------------------------------------------------- カーネル

async def test_crawl_from_chat_and_inbox_masks_and_hides_rooms(kernel):
    _use_mock(kernel)
    events = []
    kernel.subscribe(lambda ev, d: events.append((ev, d)))
    mock.SCRIPT.append("うん")
    await kernel.post("dm:nanakiba_iroha", "アリエクで基板探してたら可愛い服が出てきた。連絡は me@example.com")
    await kernel.wait("dm:nanakiba_iroha")
    (kernel.hub.inbox / "order.eml").write_bytes(
        "From: shop@example.com\nTo: sensei@example.com\nSubject: ご注文ありがとうございます\n\n"
        "ゲーム基板 1点を発送しました。\n".encode("utf-8"))
    mock.SCRIPT.append(_reply([
        {"source": "chat", "topic": "基板探しで服を発見", "summary": "アリエクで基板を探していたら服が出た。", "tags": ["買い物"]},
        {"source": "inbox", "topic": "ゲーム基板が発送", "summary": "注文したゲーム基板が発送された。", "tags": ["買い物"]},
    ], report="ｱﾘｴｸ ﾐﾃﾙﾖ…"))
    res = await kernel.hub_crawl()
    assert len(res["added"]) == 2
    seeds = kernel.hub.seeds()
    assert {s["scope"] for s in seeds} == {"PRIVATE_CORE"}
    # 読んだメールは done/ へ
    assert not (kernel.hub.inbox / "order.eml").exists() and (kernel.hub.inbox / "done" / "order.eml").exists()
    st = [d for ev, d in events if ev == "sabbath.status"]
    assert st[0]["state"] == "peek" and st[-1]["state"] == "sparkle" and st[-1]["text"] == "ｱﾘｴｸ ﾐﾃﾙﾖ…"
    # 2回目は新しい材料が無いのでモデルを呼ばない
    res2 = await kernel.hub_crawl()
    assert res2["skipped"] == "nothing_new"


async def test_prompt_has_only_user_text_masked(kernel, monkeypatch):
    _use_mock(kernel)
    got = {}
    import ttl.adapters as adapters_mod

    async def fake_one_shot(adapter, spec, text):
        got["system"], got["text"], got["model"] = spec.system_context, text, spec.model
        return _reply([])

    monkeypatch.setattr(adapters_mod, "one_shot", fake_one_shot)
    mock.SCRIPT.append("いろはの返事だよ、秘密の話")
    await kernel.post("dm:nanakiba_iroha", "@Claude 090-1111-2222 に電話した")
    await kernel.wait("dm:nanakiba_iroha")
    await kernel.hub_crawl()
    assert "電話した" in got["text"] and "090-1111-2222" not in got["text"]
    assert "いろはの返事" not in got["text"]  # キャラの言葉は渡さない
    assert "dm:nanakiba_iroha" not in got["text"] and "@Claude" not in got["text"]


async def test_crawl_without_key_does_not_advance(kernel, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    (kernel.hub.inbox / "memo.txt").write_text("新しいキーボードを買った", encoding="utf-8")
    res = await kernel.hub_crawl()
    assert res["skipped"] == "no_key"
    assert (kernel.hub.inbox / "memo.txt").exists()  # 読み直せるように残す


async def test_bad_json_keeps_material(kernel):
    _use_mock(kernel)
    (kernel.hub.inbox / "memo.txt").write_text("新しいキーボードを買った", encoding="utf-8")
    mock.SCRIPT.append("JSONじゃない返事")
    res = await kernel.hub_crawl()
    assert res["skipped"] == "failed" and (kernel.hub.inbox / "memo.txt").exists()


async def test_tick_respects_interval_and_switch(kernel):
    _use_mock(kernel)
    (kernel.hub.inbox / "memo.txt").write_text("新しいキーボードを買った", encoding="utf-8")
    mock.SCRIPT.append(_reply([{"source": "inbox", "topic": "キーボード購入", "summary": "新しいキーボードを買った。"}]))
    assert await kernel.hub_tick() == 1
    (kernel.hub.inbox / "memo2.txt").write_text("また買った", encoding="utf-8")
    assert await kernel.hub_tick() == 0  # interval_min（60分）が経っていない
    kernel.settings.set("neutral_hub.enabled", False)
    assert await kernel.hub_tick(now=time.time() + 7200) == 0
    assert kernel.hub_status()["sabbath"]["state"] == "sleep"


def _make_idle(kernel, cid, minutes, **extra):
    char = kernel.registry.get(cid)
    st = memory.load_state(char)
    st["last_chat_time"] = int(time.time() - minutes * 60)
    st.update(extra)
    memory.save_state(char, st)
    return char


async def test_heartbeat_injects_one_unconsumed_seed(kernel):
    kernel.hub.add([{"source": "trend", "topic": "新作プリン発売", "summary": "コンビニで固めプリンが出た。"}])
    _make_idle(kernel, "nanakiba_iroha", 180)
    events = []
    kernel.subscribe(lambda ev, d: events.append((ev, d)))
    mock.SCRIPT.append("そういえばさー、プリン出たんだって！")
    assert await kernel.heartbeat_tick(dt=600, rng=Always()) == ["nanakiba_iroha"]
    await kernel.wait("dm:nanakiba_iroha")
    ping = kernel.rooms.history("dm:nanakiba_iroha")[0]["text"]
    assert ping.startswith(hb.PING_TAG) and "固めプリン" in ping and "そういえばさー" in ping
    seed = kernel.hub.seeds()[0]
    assert seed["consumed_by"] == ["nanakiba_iroha"]
    fired = [d for ev, d in events if ev == "heartbeat.fired"][0]
    assert fired["recall"] == seed["id"]
    assert any(ev == "sabbath.status" and d["state"] == "happy" for ev, d in events)


async def test_heartbeat_private_seed_needs_unlock(kernel):
    kernel.hub.add([{"source": "chat", "topic": "基板探し", "summary": "基板を探していた。"}])
    _make_idle(kernel, "nanakiba_iroha", 180)
    mock.SCRIPT.append("ねぇ")
    await kernel.heartbeat_tick(dt=600, rng=Always())
    await kernel.wait("dm:nanakiba_iroha")
    assert "基板" not in kernel.rooms.history("dm:nanakiba_iroha")[0]["text"]
    assert kernel.hub.seeds()[0]["consumed_by"] == []


def test_server_and_cli_status(paths, capsys):
    from ttl import cli

    assert cli.main(["hub", "feed", "add", "https://example.com/rss"]) == 0
    assert cli.main(["hub"]) == 0
    out = capsys.readouterr().out
    assert "https://example.com/rss" in out and "中立ハブ: ON" in out
    assert cli.main(["hub", "off"]) == 0
    assert "OFF" in capsys.readouterr().out


# ---------------------------------------------------------------- v2 機能群


def test_prompts_are_strictly_neutral():
    assert "ユーザー" in nh.CRAWL_SYSTEM
    assert "せんせー" not in nh.CRAWL_SYSTEM
    assert "せんせー" not in nh.RESEARCH_SYSTEM
    assert "せんせー" not in nh.COMMAND_SYSTEM


def test_stickies_store_and_real_powerup_events(kernel):
    events = []
    kernel.subscribe(lambda ev, d: events.append((ev, d)))
    item = kernel.hub_sticky_add("ビルド確認", owner="nanakiba_tasko")
    assert item["text"] == "ビルド確認" and item["owner"] == "nanakiba_tasko"
    st = [d["state"] for ev, d in events if ev == "sabbath.status"]
    assert st[:2] == ["powerup", "happy"]
    assert any(ev == "hub.stickies" and len(d["stickies"]) == 1 for ev, d in events)

    hit = kernel.hub_sticky_done("ビルド")
    assert hit is not None and hit["done"] is True
    assert kernel.hub.stickies() == []
    assert len(kernel.hub.stickies(include_done=True)) == 1


def test_gather_github_collects_commits_and_prs_without_duplicates():
    commits_v1 = [
        {"sha": "aaa111222333", "commit": {"message": "feat: sabbath v2\ndetails"}},
        {"sha": "bbb444555666", "commit": {"message": "fix: typo"}},
    ]
    pulls_v1 = [
        {"number": 55, "state": "open", "title": "Sabbath v2", "updated_at": "2026-11-29T00:00:00Z"},
    ]

    def fake_api_v1(ep):
        if "/commits" in ep:
            return commits_v1
        if "/pulls" in ep:
            return pulls_v1
        return []

    body1, seen1 = nh.gather_github(["wkz/Tusk_ToxicLove"], {}, api=fake_api_v1)
    assert "feat: sabbath v2" in body1 and "aaa111222333" in body1
    assert seen1["wkz/Tusk_ToxicLove"] == "aaa111222333"

    body2, seen2 = nh.gather_github(["wkz/Tusk_ToxicLove"], seen1, api=fake_api_v1)
    assert body2 == ""

    commits_v2 = [{"sha": "ccc777888999", "commit": {"message": "feat: stickies"}}] + commits_v1
    body3, seen3 = nh.gather_github(
        ["wkz/Tusk_ToxicLove"],
        seen2,
        api=lambda ep: commits_v2 if "/commits" in ep else pulls_v1,
    )
    assert "feat: stickies" in body3 and "feat: sabbath v2" not in body3
    assert seen3["wkz/Tusk_ToxicLove"] == "ccc777888999"


async def test_gather_browser_public_private_dedup_and_hands_off():
    class FakeBrowser:
        available = True

        def __init__(self, pages, fail_on=None):
            self.pages = pages
            self.fail_on = fail_on
            self.calls = []
            self._cur = ""

        async def call(self, action, args=None, *, who=None, timeout=20.0):
            self.calls.append((action, args, who))
            if self.fail_on and action == "open" and args.get("url") == self.fail_on:
                raise RuntimeError("いまユーザーが触らないで（hands_off）状態だよ")
            if action == "open":
                self._cur = args["url"]
                return {"ok": True}
            if action == "read":
                return self.pages[self._cur]
            return {}

    pages = {
        "https://trends.example.com": {"title": "急上昇ワード", "text": "新作ゲームが話題になっている"},
        "https://x.com/home": {"title": "タイムライン", "text": "フォロワーが基板設計の話をしている"},
    }
    br = FakeBrowser(pages)
    entries = ["https://trends.example.com", {"url": "https://x.com/home", "private": True}]
    pub, priv, hashes = await nh.gather_browser(br, entries, {})
    assert "急上昇ワード" in pub and "タイムライン" not in pub
    assert "タイムライン" in priv and "急上昇ワード" not in priv
    assert all(who == nh.SABBATH_WHO for _, _, who in br.calls)

    # 変化がなければ2回目は空
    pub2, priv2, _ = await nh.gather_browser(br, entries, hashes)
    assert pub2 == "" and priv2 == ""

    # hands_off なら静かに中断して後続URLへ進まない
    br_off = FakeBrowser(pages, fail_on="https://trends.example.com")
    pub3, priv3, _ = await nh.gather_browser(br_off, entries, {})
    assert pub3 == "" and priv3 == ""
    assert len(br_off.calls) == 1


async def test_crawl_github_browser_and_origin_room(kernel):
    _use_mock(kernel)
    kernel.settings.set("neutral_hub.github_repos", ["wkz/Tusk_ToxicLove"])
    kernel.settings.set("neutral_hub.github_from_memory_sync", False)
    kernel.settings.set("neutral_hub.browser_urls", [
        "https://trends.example.com",
        {"url": "https://x.com/home", "private": True},
    ])

    class FakeBrowser:
        available = True

        async def call(self, action, args=None, *, who=None, timeout=20.0):
            if action == "open":
                self._u = args["url"]
                return {"ok": True}
            if self._u == "https://trends.example.com":
                return {"title": "検索ランキング", "text": "今日は新作アニメが1位"}
            return {"title": "TL", "text": "知り合いがイベント準備中"}

    kernel.browser = FakeBrowser()
    mock.SCRIPT.append("うん")
    await kernel.post("dm:nanakiba_iroha", "今日はサバスちゃんの改造してるよ")
    await kernel.wait("dm:nanakiba_iroha")

    def fake_gh(ep):
        if "/commits" in ep:
            return [{"sha": "deadbeef1234", "commit": {"message": "feat: add sabbath hub"}}]
        return []

    mock.SCRIPT.append(_reply([
        {"source": "chat", "topic": "サバスちゃん改造中", "summary": "ユーザーはサバスちゃんを改造している。"},
        {"source": "github", "topic": "TTLにサバスハブ追加", "summary": "Tusk_ToxicLove に新コミットが入った。"},
        {"source": "browser", "topic": "新作アニメが検索1位", "summary": "検索ランキングで新作アニメが1位だった。"},
        {"source": "browser_private", "topic": "TLでイベント準備", "summary": "タイムラインでイベント準備の話題が出ていた。"},
    ], report="ｲﾛｲﾛ ﾐﾂｹﾀﾖ！"))

    res = await kernel.hub_crawl(github_api=fake_gh)
    by_topic = {s["topic"]: s for s in res["added"]}
    assert by_topic["サバスちゃん改造中"]["scope"] == "PRIVATE_CORE"
    assert by_topic["サバスちゃん改造中"]["origin_room"] == "dm:nanakiba_iroha"
    assert by_topic["TTLにサバスハブ追加"]["scope"] == "PRIVATE_CORE"
    assert by_topic["新作アニメが検索1位"]["scope"] == "PUBLIC_SAFE"
    assert by_topic["TLでイベント準備"]["scope"] == "PRIVATE_CORE"
    assert by_topic["TLでイベント準備"]["source"] == "browser"


async def test_cold_start_chat_seed_and_same_room_echo_avoidance(kernel):
    kernel.hub.add([
        {"source": "trend", "topic": "新作プリン", "summary": "固めプリンが発売。"},
        {"source": "chat", "topic": "さっきの作業", "summary": "ユーザーはビルドしていた。", "origin_room": "dm:nanakiba_iroha"},
    ])
    iroha = _make_idle(kernel, "nanakiba_iroha", 60, private_mode_unlocked=True)
    iroha_room = kernel.rooms.get("dm:nanakiba_iroha")
    iroha_state = memory.load_state(iroha)

    # 30分未満なら注入しない
    assert kernel.hub_seed_for_chat(iroha, iroha_room, iroha_state, elapsed_min=5.0) is None

    # 60分経過：同じ部屋発の直近シードは避け、trend の方を渡す
    picked = kernel.hub_seed_for_chat(iroha, iroha_room, iroha_state, elapsed_min=60.0)
    assert picked is not None and picked["title"] == "新作プリン"
    # trend 消費後、同室発の直近シードしか残らないので iroha にはもう渡さない
    assert kernel.hub_seed_for_chat(iroha, iroha_room, iroha_state, elapsed_min=60.0) is None

    # 別ルームのキャラ（個チャ解禁済み）なら dm:nanakiba_iroha 発のシードも受け取れる
    other_id = next(c.character_id for c in list(kernel.registry) if c.character_id != "nanakiba_iroha")
    other = _make_idle(kernel, other_id, 60, private_mode_unlocked=True)
    other_room = kernel.rooms.get(f"dm:{other_id}")
    other_state = memory.load_state(other)
    got_titles = set()
    for _ in range(2):
        p = kernel.hub_seed_for_chat(other, other_room, other_state, elapsed_min=60.0)
        if p:
            got_titles.add(p["title"])
    assert "さっきの作業" in got_titles


async def test_hub_command_fast_paths_research_and_tools(kernel, monkeypatch):
    from ttl import web as web_mod
    from ttl.tools import ToolCall

    _use_mock(kernel)
    r1 = await kernel.hub_command("付箋: サーバー確認")
    assert r1["ok"] and r1["action"] == "sticky_add"
    assert len(kernel.hub.stickies()) == 1

    r2 = await kernel.hub_command("完了 サーバー確認")
    assert r2["ok"] and r2["action"] == "sticky_done"
    assert kernel.hub.stickies() == []

    r3 = await kernel.hub_command("リポ追加 wkz/Tusk_ToxicLove")
    assert r3["ok"] and "wkz/Tusk_ToxicLove" in kernel.settings.get("neutral_hub.github_repos")

    r4 = await kernel.hub_command("URL追加 https://x.com/home ログイン")
    assert r4["ok"]
    urls = kernel.settings.get("neutral_hub.browser_urls")
    assert any(isinstance(u, dict) and u.get("url") == "https://x.com/home" and u.get("private") for u in urls)

    async def fake_search(q, *, backend="auto", model=None):
        return "Python 3.12 の要点まとめ\n\n出典：\n- Python Docs https://docs.python.org/3.12/"

    monkeypatch.setattr(web_mod, "search", fake_search)
    mock.SCRIPT.append("Python 3.12 は型パラメータ構文などが追加された。")
    events = []
    kernel.subscribe(lambda ev, d: events.append((ev, d)))
    r5 = await kernel.hub_command("調べて Python 3.12")
    assert r5["ok"] and r5["action"] == "research"
    assert "Python 3.12" in r5["reply"]
    assert any(ev == "sabbath.status" and d["state"] == "powerup" for ev, d in events)
    assert len(kernel.hub_status()["log"]) >= 5

    # キャラ用ツール sabbath_sticky / sabbath_research も使える
    from ttl.kernel import Turn
    iroha = kernel.registry.get("nanakiba_iroha")
    room = kernel.rooms.get("dm:nanakiba_iroha")
    tb = kernel._toolbox(Turn(room=room, start_index=0), iroha)
    names = {s.name for s in tb.specs_for("chat")}
    assert "sabbath_sticky" in names and "sabbath_research" in names
    res_add = await tb.run(ToolCall(call_id="c1", name="sabbath_sticky", args={"action": "add", "text": "原稿チェック"}))
    assert not res_add.is_error and "原稿チェック" in res_add.content
    mock.SCRIPT.append("要点：テスト成功。")
    res_rs = await tb.run(ToolCall(call_id="c2", name="sabbath_research", args={"query": "テスト"}))
    assert not res_rs.is_error and "要点" in res_rs.content


async def test_dedicated_sabbath_clock_lifecycle(kernel):
    await kernel.start()
    try:
        assert kernel._sabbath_clock is not None and not kernel._sabbath_clock.done()
    finally:
        await kernel.stop()
    assert kernel._sabbath_clock is None


def test_distill_seeds_keep_private_out_of_locked_chars_and_groups(kernel):
    """蒸留に渡すシード：PRIVATE_CORE は解禁済みキャラの個チャだけ。前回の蒸留より前のものは渡さない。"""
    from ttl import distill

    kernel.hub.add([
        {"source": "chat", "topic": "基板探し", "summary": "別の部屋で基板を探していた。"},
        {"source": "trend", "topic": "新作プリン発売", "summary": "コンビニで固めプリンが出た。"},
    ])
    char = kernel.registry.get("nanakiba_iroha")
    dm = "dm:nanakiba_iroha"
    text = distill._recent_hub_seeds(kernel, char, dm)
    assert "固めプリン" in text and "[trend] 新作プリン発売" in text
    assert "基板" not in text  # 解禁前は会話由来のシードを読ませない

    _make_idle(kernel, "nanakiba_iroha", 0, private_mode_unlocked=True)
    assert "基板" in distill._recent_hub_seeds(kernel, char, dm)
    group = next((r for r in kernel.rooms.list() if r.kind == "group"), None)
    if group is not None:
        assert "基板" not in distill._recent_hub_seeds(kernel, char, group.room_id)

    _make_idle(kernel, "nanakiba_iroha", 0, last_distill_time=int(time.time()) + 60)
    assert distill._recent_hub_seeds(kernel, char, dm) == "（なし）"  # 前回の蒸留までに読んだ分は繰り返さない


async def test_research_via_builtin_browser_saves_private_seed(kernel):
    """内蔵ブラウザで読んだ下調べ（ログイン中のページかもしれない）は PRIVATE_CORE のシードにする。"""

    class FakeBrowser:
        available = True

        async def call(self, op, args, who=None, timeout=0):
            if op == "read":
                return {"url": "https://mail.example.com/inbox", "title": "受信箱", "text": "請求書が届いています"}
            return {}

    kernel.browser = FakeBrowser()
    kernel.settings.set("neutral_hub.adapter", "off")
    res = await kernel.hub_research("受信箱", url="https://mail.example.com/inbox", save_seed=True)
    assert res["seed"] is not None
    assert res["seed"]["scope"] == "PRIVATE_CORE" and res["seed"]["source"] == "browser"



async def test_screen_watch_crawl_zero_api_and_dedup(kernel, monkeypatch):
    """定期見守りの画面監視：API 0円で撮影し、ハッシュ変化時だけ artifact.open ＋ PRIVATE_CORE シード化。"""
    calls = []
    events = []
    kernel.subscribe(lambda ev, d: events.append((ev, d)))

    def fake_capture(workspace, title, *, mode="still", fps=5, duration=1.0, pid=None, gamerseye_cfg=None, max_keep=30, now=None):
        calls.append((title, mode))
        watch_dir = workspace / "images" / "sabbath_watch"
        watch_dir.mkdir(parents=True, exist_ok=True)
        idx = len(calls)
        p = watch_dir / f"win_{idx}.png"
        p.write_bytes(b"png")
        return {
            "ok": True,
            "path": f"images/sabbath_watch/win_{idx}.png",
            "abs_path": str(p),
            "title": "龍頂!! 電脳積層都市",
            "pid": 1234,
            "width": 1280,
            "height": 720,
            "bytes": 3,
            "hash": "hash_v1" if idx <= 2 else "hash_v2",
            "mode": mode,
        }

    monkeypatch.setattr(nh, "capture_window", fake_capture)
    kernel.settings.set("neutral_hub.adapter", "off")  # API キーもアダプタも無しで動く
    kernel.settings.set("neutral_hub.screen_windows", ["龍頂"])
    kernel.settings.set("neutral_hub.screen_open_artifact", True)  # 既定は False（自動巡回で右の画面を奪わない）

    r1 = await kernel.hub_crawl(reason="timer", now=1_700_000_000)
    assert len(r1["added"]) == 1
    sd1 = r1["added"][0]
    assert sd1["source"] == "screen"
    assert sd1["scope"] == "PRIVATE_CORE"
    assert sd1["artifact_path"] == "images/sabbath_watch/win_1.png"
    assert any(ev == "artifact.open" and d["path"] == "images/sabbath_watch/win_1.png" for ev, d in events)

    # 2回目：ハッシュが同じなのでシードは増えず、重複画像も消される
    events.clear()
    r2 = await kernel.hub_crawl(reason="timer", now=1_700_000_120)
    assert r2["added"] == [] and r2["skipped"] == "nothing_new"
    assert not (kernel.workspace_for(name="default") / "images/sabbath_watch/win_2.png").exists()

    # 3回目：ハッシュ変化で新しいシードが立つ
    r3 = await kernel.hub_crawl(reason="timer", now=1_700_000_240)
    assert len(r3["added"]) == 1
    assert r3["added"][0]["artifact_path"] == "images/sabbath_watch/win_3.png"


async def test_sabbath_watch_tool_command_and_heartbeat_prompt(kernel, monkeypatch):
    """sabbath_watch ツール（still / burst）、命令ハブの 画面:/動画:/画面追加:、Heartbeat 案内を検証。"""
    from ttl.kernel import Turn
    from ttl.tools import ToolCall

    events = []
    kernel.subscribe(lambda ev, d: events.append((ev, d)))

    def fake_capture(workspace, title, *, mode="still", fps=5, duration=1.0, pid=None, gamerseye_cfg=None, max_keep=30, now=None):
        ext = "webp" if mode == "burst" else "png"
        rel = f"images/sabbath_watch/cap.{ext}"
        return {
            "ok": True,
            "path": rel,
            "abs_path": str(workspace / rel),
            "title": f"Win({title})",
            "pid": 999,
            "width": 800,
            "height": 600,
            "bytes": 1024,
            "hash": "h1",
            "mode": mode,
        }

    monkeypatch.setattr(nh, "capture_window", fake_capture)
    kernel.settings.set("neutral_hub.adapter", "off")

    # 1) 命令ハブのショートカット（画面追加 / 画面: / 動画:）
    r_add = await kernel.hub_command("画面追加: Siege")
    assert r_add["ok"] and "Siege" in kernel.settings.get("neutral_hub.screen_windows")

    r_still = await kernel.hub_command("画面: Siege")
    assert r_still["ok"] and r_still["action"] == "screen_watch"
    assert r_still["watch"]["mode"] == "still"
    assert any(ev == "artifact.open" and d["path"] == "images/sabbath_watch/cap.png" for ev, d in events)

    events.clear()
    r_burst = await kernel.hub_command("動画: Siege")
    assert r_burst["ok"] and r_burst["watch"]["mode"] == "burst"
    assert any(ev == "artifact.open" and d["path"] == "images/sabbath_watch/cap.webp" for ev, d in events)

    # 2) キャラ用ツール sabbath_watch（burst で右画面へ飛ばす）
    iroha = kernel.registry.get("nanakiba_iroha")
    room = kernel.rooms.get("dm:nanakiba_iroha")
    # 既定ではキャラに渡さない
    tb0 = kernel._toolbox(Turn(room=room, start_index=0), iroha)
    res0 = await tb0.run(ToolCall(call_id="w0", name="sabbath_watch", args={"title": "龍頂"}))
    assert res0.is_error
    kernel.settings.set("neutral_hub.watch_tool", True)
    tb = kernel._toolbox(Turn(room=room, start_index=0), iroha)
    assert "sabbath_watch" in {s.name for s in tb.specs_for("chat")}
    asked = []

    async def approve(payload):
        asked.append(payload)
        return True

    tb.ctx.request_approval = approve
    res = await tb.run(ToolCall(call_id="w1", name="sabbath_watch", args={"title": "龍頂", "mode": "burst", "duration": 1.0}))
    assert not res.is_error and "images/sabbath_watch/cap.webp" in res.content
    assert asked and asked[0]["tool"] == "sabbath_watch" and "龍頂" in asked[0]["command"]

    async def deny(payload):
        return False

    tb.ctx.request_approval = deny
    res_no = await tb.run(ToolCall(call_id="w2", name="sabbath_watch", args={"title": "龍頂"}))
    assert res_no.is_error

    # 3) Heartbeat の ping_text が screen シードの時は view_image / sabbath_watch を案内する
    verdict = hb.Verdict(fire=True, reason="test", mode="base", ping="normal", prob=1.0, dice=0.1, directive="様子を見る")
    txt = hb.ping_text(verdict, {"kind": "seed", "source": "screen", "title": "画面「Siege」12:00", "excerpt": "パス: images/sabbath_watch/cap.png"})
    assert "view_image" in txt and "sabbath_watch" in txt



def test_crawl_does_not_open_artifact_by_default():
    """自動巡回の画面撮影は既定で右の画面を開かない（監査 2026-12-04 #32）。"""
    from ttl.settings import DEFAULTS
    assert DEFAULTS["neutral_hub"]["screen_open_artifact"] is False
    assert DEFAULTS["neutral_hub"]["watch_tool"] is False


def test_resolve_gamerseye_ignores_workspace(tmp_path, monkeypatch):
    """ワークスペースに置いた gamerseye/ は使わない（AI が書いた runner.py を実行しない。監査 2026-12-04 #2）。"""
    import pytest
    ws = tmp_path / "ws"
    (ws / "gamerseye" / "gamerseye_core").mkdir(parents=True)
    (ws / "gamerseye" / "gamerseye_core" / "runner.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
    monkeypatch.delenv("GAMERSEYE_DIR", raising=False)
    monkeypatch.setattr(nh.Path, "home", classmethod(lambda cls: tmp_path / "nohome"))
    with pytest.raises(FileNotFoundError):
        nh.resolve_gamerseye(ws, {})
    ok = tmp_path / "ge"
    (ok / "gamerseye_core").mkdir(parents=True)
    (ok / "gamerseye_core" / "runner.py").write_text("", encoding="utf-8")
    monkeypatch.setenv("GAMERSEYE_DIR", str(ok))
    assert nh.resolve_gamerseye(ws, {})[1] == ok


def test_screen_command_needs_colon():
    """区切りはコロンだけ。ふつうの会話を撮影命令にしない（監査 2026-12-04 #31）。"""
    for text in ("画面 きれいだね", "動画 見たい", "撮って ください", "watch youtube"):
        cmd = nh.parse_command_fast(text)
        assert not cmd or cmd.get("action") != "screen_watch", text
    assert nh.parse_command_fast("画面: Siege")["action"] == "screen_watch"
