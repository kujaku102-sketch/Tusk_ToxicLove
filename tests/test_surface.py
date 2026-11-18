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
