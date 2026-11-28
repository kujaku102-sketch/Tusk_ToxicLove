"""返事を短い吹き出しに分けて連投する（split_reply.py ＋ surface.Shaper、TTL だけ）。"""

import json

from conftest import surface_records
from ttl import memory, split_reply
from ttl.adapters import mock
from ttl.rooms import Room
from ttl.surface import Shaper

DM = "dm:nanakiba_iroha"


def _shape(chunks, **kw):
    s = Shaper(room_id="r", turn_id="t", speaker="c", speaker_name="C", mode="default", modes={},
               split_reply=kw.pop("split_reply", True), **kw)
    recs = []
    for c in chunks:
        recs += s.feed(c)
    recs += s.finish()
    return s, [r for r in recs if r["type"] == "speech"]


def _bubbles(s):
    return split_reply.parts(s.spoken_text)


# ------------------------------------------------------------------ 整形


def test_blank_line_starts_next_bubble():
    s, recs = _shape(["えー、また来たの？ 暇なんだ〜。\n\nまあいいけど。何して", "遊ぶ？\n\n\n"])
    assert _bubbles(s) == ["えー、また来たの？暇なんだ〜。", "まあいいけど。何して遊ぶ？"]
    assert [r["bubble"] for r in recs if r["text"]] == [0, 0, 1]
    assert recs[-1]["is_final"]


def test_too_many_sentences_are_split_without_blank_line():
    """空行を入れずに長く話しても、2文たまったら次の吹き出しへ（20文字のかたまりが文をまたいでも）。"""
    s, _ = _shape(["了解。それで行こう。次はテスト書く？それとも先にPR出す？どっちでもいいよ。"])
    assert _bubbles(s) == ["了解。それで行こう。", "次はテスト書く？それとも先にPR出す？", "どっちでもいいよ。"]


def test_short_exclamations_stay_together():
    s, _ = _shape(["えっ！ほんと！？すごいじゃん。"])
    assert _bubbles(s) == ["えっ！ほんと！？すごいじゃん。"]


def test_max_bubbles_merges_the_rest():
    s, _ = _shape(["いち。\n\nに。\n\nさん。\n\nよん。\n\nご。"], max_bubbles=3)
    assert _bubbles(s) == ["いち。", "に。", "さん。よん。ご。"]


def test_code_block_keeps_blank_lines_and_card():
    s, recs = _shape(["見てみるね。\n\n```py\nx = 1\n\ny = 2\n```\n\nこうなってた。"])
    assert _bubbles(s) == ["見てみるね。", "こうなってた。"]


def test_off_is_unchanged():
    s, recs = _shape(["えー、また来たの？\n\nまあいいけど。"], split_reply=False)
    assert s.spoken_text == "えー、また来たの？まあいいけど。"
    assert all("bubble" not in r for r in recs)


# ------------------------------------------------------------------ ON/OFF


class _S:
    def __init__(self, cfg):
        self.data = {"chat": {"split_reply": cfg}}

    def get(self, key, default=None):
        node = self.data
        for p in key.split("."):
            if not isinstance(node, dict) or p not in node:
                return default
            node = node[p]
        return node

    def set(self, key, value):
        parts = key.split(".")
        node = self.data
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = value


def test_enabled_resolution():
    room = Room(room_id="g", kind="group", display_name="g", members=["a", "b"])
    s = _S({"enabled": True, "off_characters": ["b"]})
    assert split_reply.enabled(s, "a", room)
    assert not split_reply.enabled(s, "b", room)
    assert not split_reply.enabled(s, "a", room, kind="work")  # 作業の時は分けない
    room.split_reply = True
    assert split_reply.enabled(s, "b", room)  # グループの設定が勝つ
    room.split_reply = False
    assert not split_reply.enabled(s, "a", room)
    split_reply.set_character(s, "b", True)
    assert s.get("chat.split_reply.off_characters") == []


def test_one_line_for_group_input():
    assert split_reply.one_line("あ。\n\nい。") == "あ。 / い。"
    assert split_reply.one_line("あ。") == "あ。"


# ------------------------------------------------------------------ カーネルで通す


async def test_kernel_stores_one_message_with_bubbles(kernel, paths):
    """履歴は1発言1件（既読位置の件数は変わらない）。吹き出しは空行。手元メモ③は1行。プロンプトに一言。"""
    iroha = kernel.registry.get("nanakiba_iroha")
    mock.SCRIPT.append("ふーん、そうなんだ。\n\nで、次は何するの？")
    await kernel.post(DM, "設計の話しよ")
    await kernel.wait(DM)
    hist = kernel.rooms.history(DM)
    chars = [m for m in hist if m["kind"] == "char"]
    assert len(chars) == 1 and len(hist) == 2
    assert split_reply.parts(chars[0]["text"]) == ["ふーん、そうなんだ。", "で、次は何するの？"]
    assert kernel.seen[(DM, iroha.character_id)] == kernel.rooms.count(DM)
    recs = [r for r in surface_records(paths) if r["type"] == "speech" and r.get("text")]
    assert {r["bubble"] for r in recs} == {0, 1}
    pad = memory.read_scratchpad(iroha, DM)
    assert "ふーん、そうなんだ。 / で、次は何するの？" in pad  # 正本は1行のまま
    asm = kernel.last_assembled[(DM, iroha.character_id)]
    assert "[TTLの吹き出し]" in asm.layer_b_snapshot
    # 控え（モデルへ渡す履歴）は空行つきのまま：次のターンも同じ形で話すように
    st = kernel.session_stores[(DM, iroha.character_id)]
    assert "\n\n" in st.turns[-1].assistant_text


async def test_kernel_off_for_character(kernel, paths):
    iroha = kernel.registry.get("nanakiba_iroha")
    kernel.set_split_reply("nanakiba_iroha", False)
    assert not next(c for c in kernel.character_list() if c["character_id"] == "nanakiba_iroha")["split_reply"]
    mock.SCRIPT.append("ふーん、そうなんだ。\n\nで、次は何するの？")
    await kernel.post(DM, "設計の話しよ")
    await kernel.wait(DM)
    said = [m for m in kernel.rooms.history(DM) if m["kind"] == "char"][-1]["text"]
    assert "\n" not in said
    asm = kernel.last_assembled[(DM, iroha.character_id)]
    assert "[TTLの吹き出し]" not in asm.layer_b_snapshot


async def test_group_setting_and_other_chars_hear_one_line(kernel, paths):
    kernel.rooms.create_group("dev", "開発会議", ["nanakiba_iroha", "claude"])
    room = await kernel.update_room("dev", {"split_reply": True})
    assert room.to_json()["split_reply"] is True
    saved = json.loads((paths.rooms / "dev.json").read_text(encoding="utf-8"))
    assert saved["split_reply"] is True
    mock.SCRIPT.clear()
    mock.SCRIPT.extend(["見てるよ〜。\n\nなになに？", "はい。"])
    await kernel.post("dev", "ふたりとも見てる？")
    await kernel.wait("dev")
    mock.SCRIPT.clear()
    hist = kernel.rooms.history("dev")
    iroha_msg = next(m for m in hist if m.get("speaker") == "nanakiba_iroha")
    assert "\n\n" in iroha_msg["text"]
    kernel.seen.pop(("dev", "claude"), None)
    heard, _ = kernel._input_for(kernel.rooms.get("dev"), kernel.registry.get("claude"),
                                 type("L", (), {"last_seen": 0})())
    assert "見てるよ〜。 / なになに？" in heard
    room = await kernel.update_room("dev", {"split_reply": None})
    assert "split_reply" not in room.to_json()


async def test_kernel_keeps_spoken_code_and_links_in_history(kernel, paths):
    """話したコード・URL は履歴の atts に残る（画面で色づけして出す）。text は今までどおり話した言葉だけ。"""
    mock.SCRIPT.append("これ見て。\n```js\nconst a = 1;\n```\n\nあと https://example.com もね。")
    await kernel.post(DM, "コード見せて")
    await kernel.wait(DM)
    msg = [m for m in kernel.rooms.history(DM) if m["kind"] == "char"][-1]
    assert "const" not in msg["text"] and "http" not in msg["text"]
    assert [(a["kind"], a["preview"]) for a in msg["atts"]] == [("code", "const a = 1;"), ("link", "https://example.com")]
    assert msg["atts"][0]["language"] == "js"
