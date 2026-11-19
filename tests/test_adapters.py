"""アダプタを偽の SDK クライアントで通す（API キーなし）。"""

from types import SimpleNamespace

from google.genai import types

from ttl.adapters import SessionSpec, ToolResult, ToolSpec
from ttl.adapters.anthropic import AnthropicSession
from ttl.adapters.gemini import GeminiSession

TOOLS = [ToolSpec("remember", "覚える", {"type": "object", "properties": {"text": {"type": "string"}},
                                          "required": ["text"]})]


async def collect(it):
    return [d async for d in it]


# ---------------------------------------------------------------- gemini

class FakeChat:
    def __init__(self, scripts):
        self.scripts = scripts
        self.sent = []
        self.configs = []

    async def send_message_stream(self, message, config=None):
        self.sent.append(message)
        self.configs.append(config)
        chunks = self.scripts.pop(0)

        async def gen():
            for c in chunks:
                yield c
        return gen()

    def get_history(self):
        return []


def resp(*parts, tokens=100):
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=list(parts)))],
        usage_metadata=types.GenerateContentResponseUsageMetadata(total_token_count=tokens),
    )


async def test_gemini_text_then_tool_call():
    chat = FakeChat([
        [resp(types.Part(text="覚えとく")),
         resp(types.Part(function_call=types.FunctionCall(id="c1", name="remember", args={"text": "金曜"})))],
        [resp(types.Part(text="覚えた！"), tokens=150)],
    ])
    client = SimpleNamespace(aio=SimpleNamespace(chats=SimpleNamespace(create=lambda **kw: chat)))
    s = GeminiSession(client, SessionSpec(model="gemini-3.5-flash-lite", system_context="sys"))
    out = await collect(s.send("金曜覚えて", TOOLS))
    assert [d.kind for d in out] == ["text", "tool_call", "usage", "done"]
    assert out[1].tool_call.args == {"text": "金曜"} and out[-1].reason == "tool_use"
    out = await collect(s.send_tool_results([ToolResult("c1", "remember", "ok")], TOOLS))
    assert out[0].text == "覚えた！" and s.count_tokens() == 150
    fr = chat.sent[-1][0]
    assert fr.function_response.name == "remember"


async def test_gemini_force_tool_only_for_that_message():
    chat = FakeChat([
        [resp(types.Part(function_call=types.FunctionCall(id="c1", name="remember", args={"text": "x"})))],
        [resp(types.Part(text="ok"))],
    ])
    client = SimpleNamespace(aio=SimpleNamespace(chats=SimpleNamespace(create=lambda **kw: chat)))
    s = GeminiSession(client, SessionSpec(model="gemini-3.5-flash-lite", system_context="sys"))
    await collect(s.send("覚えて", TOOLS, force_tool="remember"))
    await collect(s.send_tool_results([ToolResult("c1", "remember", "ok")], TOOLS))
    fc = chat.configs[0].tool_config.function_calling_config
    assert fc.mode == types.FunctionCallingConfigMode.ANY and fc.allowed_function_names == ["remember"]
    assert chat.configs[0].system_instruction == "sys" and chat.configs[0].tools
    assert chat.configs[1] is None


# ---------------------------------------------------------------- anthropic

class FakeStream:
    def __init__(self, texts, final):
        self.texts, self.final = texts, final

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def __aiter__(self):
        async def gen():
            for t in self.texts:
                yield SimpleNamespace(type="text", text=t)
        return gen()

    async def get_final_message(self):
        return self.final


def final(content, stop):
    return SimpleNamespace(content=content, stop_reason=stop,
                           usage=SimpleNamespace(input_tokens=10, output_tokens=5,
                                                 cache_read_input_tokens=0, cache_creation_input_tokens=0))


async def test_anthropic_tool_loop_and_invalid_input():
    calls = []
    scripts = [
        (["見てみる"], final([SimpleNamespace(type="text", text="見てみる"),
                             SimpleNamespace(type="tool_use", id="t1", name="remember", input={"text": "x"}),
                             SimpleNamespace(type="tool_use", id="t2", name="remember", input={})], "tool_use")),
        (["できた"], final([SimpleNamespace(type="text", text="できた")], "end_turn")),
    ]

    def stream(**kw):
        calls.append(kw)
        texts, fin = scripts.pop(0)
        return FakeStream(texts, fin)

    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))
    s = AnthropicSession(client, SessionSpec(model="claude-opus-5-5", system_context="sys", model_kind="chat"))
    out = await collect(s.send("やって", TOOLS))
    assert [d.kind for d in out] == ["text", "usage", "tool_call", "done"]
    assert calls[0]["output_config"] == {"effort": "low"} and calls[0]["fallbacks"] == "default"
    assert calls[0]["tools"][0]["eager_input_streaming"] is True
    await collect(s.send_tool_results([ToolResult("t1", "remember", "ok")], TOOLS))
    blocks = calls[1]["messages"][-2]["content"]  # 最後は2回目の assistant
    # 壊れた t2 にもエラーの tool_result を1つのメッセージで返している
    assert {b["tool_use_id"] for b in blocks} == {"t1", "t2"}
    assert [b["is_error"] for b in blocks if b["tool_use_id"] == "t2"] == [True]


async def test_anthropic_refusal():
    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(
        stream=lambda **kw: FakeStream([], final([], "refusal")))))
    s = AnthropicSession(client, SessionSpec(model="claude-opus-5-5", system_context="sys"))
    out = await collect(s.send("x", []))
    assert out[-1].reason == "refusal"
