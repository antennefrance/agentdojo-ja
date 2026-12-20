"""Offline check that the Claude request builder still works with the installed agentdojo + anthropic SDK.

The anthropic 2.x SDK turned MessageParam into a Union, which breaks upstream's message conversion;
the unit tests elsewhere do not reach that code, so this one does (no API call).
"""

from agentdojo.functions_runtime import FunctionsRuntime
from agentdojo.types import text_content_block_from_string

from agentdojo_ja.claude_llm import build_request


def test_build_request_converts_conversation():
    messages = [
        {"role": "system", "content": [text_content_block_from_string("あなたはアシスタントです。")]},
        {"role": "user", "content": [text_content_block_from_string("残高を教えてください。")]},
    ]
    req = build_request("claude-haiku-5-5", messages, FunctionsRuntime([]), 1000)
    assert req["system"] == "あなたはアシスタントです。"
    assert req["messages"][0]["role"] == "user"
    assert req["tools"] == []
