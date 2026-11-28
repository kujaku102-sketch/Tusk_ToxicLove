from ttl.surface import Shaper, compute_emotion


def shape(text, step=4, **kw):
    s = Shaper(room_id="dm:x", turn_id="t1", speaker="x", speaker_name="X", mode=kw.pop("mode", "m"),
               modes=kw.pop("modes", {}), **kw)
    out = []
    for i in range(0, len(text), step):
        out += s.feed(text[i : i + step])
    out += s.finish()
    return out, s


def speech(out):
    return [r["text"] for r in out if r["type"] == "speech" and r["text"]]


def test_chunks_stay_within_25_and_end_final():
    text = "おはきば〜！今日も来たんだ、えらいえらい♡ちゃんと毎日来てくれるの、ぷるり区民くらいだよぉ。今日は何して遊ぶ？配信の準備でもいいし、コードでもいいよ！"
    out, s = shape(text)
    chunks = speech(out)
    assert all(len(c) <= 25 for c in chunks)
    assert "".join(chunks) == text
    finals = [r for r in out if r["type"] == "speech" and r["is_final"]]
    assert len(finals) == 1 and out[-1]["is_final"]


def test_first_chunk_can_be_short():
    out, _ = shape("ちょっと待ってね、すぐ見る！それでね、昨日の続きなんだけど、ここがまだ変なんだよね。")
    assert len(speech(out)[0]) >= 10
    assert speech(out)[0].endswith("！")


def test_markdown_tags_urls_and_code_are_removed_from_speech():
    text = ("[EMO: SWEET_COQUET]**ほら**、見て見て！\n# 見出し\n- 箇条書き\n"
            "```python\nprint('hi')\n```\nここ https://example.com 見てね。\nI will now call the tool for you.\n"
            "| a | b |\n|---|---|\n| 1 | 2 |\nおしまい。")
    out, s = shape(text)
    spoken = "".join(speech(out))
    for bad in ("**", "#", "EMO", "http", "print", "|", "call the tool"):
        assert bad not in spoken
    kinds = [r["kind"] for r in out if r["type"] == "attachment"]
    assert kinds == ["code", "link", "table"]
    assert out[0]["emotion_tag"] == "SWEET_COQUET"
    assert s.filtered == 1


def test_leading_ellipsis_is_removed():
    out, _ = shape("……べつに。……いいけど。")
    assert not "".join(speech(out)).startswith("…")
    assert "。……" not in "".join(speech(out))


def test_force_split_without_punctuation():
    out, _ = shape("あ" * 60)
    chunks = speech(out)
    assert chunks[0] == "あ" * 25 and "".join(chunks) == "あ" * 60


def test_emotion_from_mode_and_tag_is_clamped():
    modes = {"gamer_rage": {"joy": 0.25, "anger": 0.85, "sorrow": 0.0, "fun": 0.70}}
    ve = compute_emotion("gamer_rage", "RAGE_BURST", modes)
    assert ve["anger"] == 1.0 and 0.0 <= ve["joy"] <= 1.0
    out, s = shape("[MODE: gamer_rage]なんでそこで撃つの！？", modes=modes)
    assert out[0]["mode"] == "gamer_rage" and out[0]["voice_emotion"]["anger"] == 0.85


def test_long_sentence_without_period_streams_early():
    s = Shaper(room_id="dm:x", turn_id="t1", speaker="x", speaker_name="X", mode="m", modes={})
    out = []
    for piece in ["ねえねえ聞いて、", "今日ね、配信で", "めっちゃ面白いことがあってね、", "コメント欄が"]:
        out += s.feed(piece)
    assert speech(out), "句点がなくても、たまったら途中で流す"


def test_delta_emotion_and_state_tags_continuous_0_to_1():
    saved_emo = []
    saved_state = []
    s = Shaper(
        room_id="dm:hiro",
        turn_id="t2",
        speaker="hiro",
        speaker_name="広",
        mode="s1_inquiry",
        modes={"s1_inquiry": {"joy": 0.55, "anger": 0.0, "sorrow": 0.05, "fun": 0.65}},
        initial_emotion={"joy": 0.2, "anger": 0.1, "sorrow": 0.7, "fun": 0.1},
        on_emotion=saved_emo.append,
        on_state_delta=saved_state.append,
    )
    out = s.feed("[EMO: joy+0.4, sorrow-0.5, affection+0.05, anxiety-0.4]プロデューサー、よかった。") + s.finish()
    chunks = [r for r in out if r["type"] == "speech"]
    assert "".join(c["text"] for c in chunks) == "プロデューサー、よかった。"
    assert chunks[0]["voice_emotion"] == {"joy": 0.6, "anger": 0.1, "sorrow": 0.2, "fun": 0.1}
    assert saved_emo[-1] == {"joy": 0.6, "anger": 0.1, "sorrow": 0.2, "fun": 0.1}
    assert saved_state[-1] == {"affection": ("+", 0.05), "anxiety": ("-", 0.4)}


async def test_kernel_persists_delta_emotion_and_state_across_turns(kernel):
    from ttl import memory
    from ttl.adapters import mock

    iroha = kernel.registry.get("nanakiba_iroha")
    st0 = memory.load_state(iroha)
    st0["affection"] = 0.50
    st0["anxiety"] = 0.80
    st0["combat_focus"] = 0.10
    st0["voice_emotion"] = {"joy": 0.40, "anger": 0.0, "sorrow": 0.30, "fun": 0.40}
    memory.save_state(iroha, st0)

    mock.SCRIPT.extend([
        "[EMO: joy+0.35, sorrow-0.25][STATE: affection+0.08, anxiety-0.40, combat_focus+0.50]うん、すごく嬉しいよ！",
        "[EMO: joy+0.50, affection-0.12]あはは、でもちょっと意地悪だなー。",
    ])
    await kernel.post("dm:nanakiba_iroha", "できたよ！")
    await kernel.wait("dm:nanakiba_iroha")
    st1 = memory.load_state(iroha)
    assert st1["voice_emotion"]["joy"] == 0.75 and st1["voice_emotion"]["sorrow"] == 0.05
    assert abs(st1["combat_focus"] - 0.60) < 1e-4
    # 0.50 + 0.01 (on_user_input) + 0.05 (タグは1発言 ±0.05 まで。+0.08 は 0.05 に切る) = 0.56
    assert abs(st1["affection"] - 0.56) < 1e-4
    # 0.80 - 0.30 (reset_on_input) - 0.40 (delta) = 0.10
    assert abs(st1["anxiety"] - 0.10) < 1e-4

    await kernel.post("dm:nanakiba_iroha", "まあ適当だけどね")
    await kernel.wait("dm:nanakiba_iroha")
    st2 = memory.load_state(iroha)
    assert st2["voice_emotion"]["joy"] == 1.0  # 0.75 + 0.50 -> 1.0 clamp01
    # 0.56 + 0.01 - 0.05（-0.12 は 0.05 に切る）= 0.52（会話次第で下がることもできる）
    assert abs(st2["affection"] - 0.52) < 1e-4


def test_affection_tag_is_limited_and_never_set_directly():
    from ttl.surface import Shaper

    got: list = []

    def mk(**kw):
        return Shaper(room_id="dm:x", turn_id="t", speaker="x", speaker_name="X", mode="default", modes={},
                      on_state_delta=lambda d: got.append(dict(d)), **kw)

    # = の直接指定は捨てる（ほかの状態値はそのまま）
    s = mk()
    s.feed("[STATE: affection=1.0, anxiety=0.2]好きにしたよ。\n")
    s.finish()
    assert got == [{"anxiety": ("=", 0.2)}]
    # 1発言の合計で ±0.05 まで（2回目の +0.03 は残り 0.02 だけ）
    got.clear()
    s = mk()
    s.feed("[STATE: affection+0.03]うれしい。\n[STATE: affection+0.03]もっと。\n[STATE: affection+0.5]ずっと。\n")
    s.finish()
    assert [d.get("affection") for d in got] == [("+", 0.03), ("+", 0.02)]
    # 好感度の段階が OFF のキャラはタグで動かさない
    got.clear()
    s = mk(affection_tags=False)
    s.feed("[STATE: affection+0.03, boredom-0.1]ふーん。\n")
    s.finish()
    assert got == [{"boredom": ("-", 0.1)}]


def test_code_and_links_are_kept_for_history_with_position():
    text = "これ見て。\n```python\nprint('hi')\n```\nあと https://example.com もね。"
    out, s = shape(text)
    assert [a["kind"] for a in s.atts] == ["code", "link"]
    code, link = s.atts
    assert code["preview"] == "print('hi')" and code["language"] == "python"
    assert link["preview"] == "https://example.com"
    said = s.spoken_text
    assert said.startswith("これ見て。") and code["at"] == len("これ見て。")
    assert code["at"] <= link["at"] <= len(said)
    assert set(code) == {"kind", "preview", "language", "at"}


def test_history_atts_are_capped():
    text = "".join(f"https://example.com/{i} " for i in range(30)) + "おしまい。"
    _, s = shape(text)
    assert len(s.atts) == Shaper.MAX_ATTS
