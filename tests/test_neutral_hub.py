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
