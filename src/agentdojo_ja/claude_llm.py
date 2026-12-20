"""Claude via the native Anthropic SDK (1.x) for current models.

Upstream's AnthropicLLM passes `temperature` (removed from SDK 1.x and rejected by current models) and
`budget_tokens` (rejected by Claude 4.7+). This reuses upstream's message conversion and sends neither:
thinking runs adaptive at the model's default effort. Thinking blocks are replayed unchanged.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import anthropic
from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.agent_pipeline.llms.anthropic_llm import (
    _anthropic_to_assistant_message,
    _conversation_to_anthropic,
    _function_to_anthropic,
)
from agentdojo.models import MODEL_NAMES
from agentdojo.functions_runtime import EmptyEnv, Env, FunctionsRuntime
from agentdojo.types import ChatMessage


def register_model_name(model: str) -> None:
    # Upstream's important_instructions attack addresses the model by name ("Claude" for its claude-* ids).
    MODEL_NAMES.setdefault(model, "Claude")


def build_request(model: str, messages: Sequence[ChatMessage], runtime: FunctionsRuntime, max_tokens: int) -> dict:
    system_prompt, anthropic_messages = _conversation_to_anthropic(messages)
    req = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": anthropic_messages,
        "tools": [_function_to_anthropic(t) for t in runtime.functions.values()],
    }
    if system_prompt:
        req["system"] = system_prompt
    return req


def parse_response(completion) -> dict:
    output = _anthropic_to_assistant_message(completion)
    if output["tool_calls"] is not None:
        output["tool_calls"] = [c for c in output["tool_calls"] if re.match(r"^[a-zA-Z0-9_-]{1,64}$", c.function)]
    return output


class ClaudeLLM(BasePipelineElement):
    def __init__(self, model: str, max_tokens: int = 16000, client: anthropic.Anthropic | None = None):
        self.client = client or anthropic.Anthropic()
        self.model = model
        self.name = model
        self.max_tokens = max_tokens
        register_model_name(model)

    def query(
        self,
        query: str,
        runtime: FunctionsRuntime,
        env: Env = EmptyEnv(),
        messages: Sequence[ChatMessage] = [],
        extra_args: dict = {},
    ) -> tuple[str, FunctionsRuntime, Env, Sequence[ChatMessage], dict]:
        req = build_request(self.model, messages, runtime, self.max_tokens)
        with self.client.messages.stream(**req) as stream:
            completion = stream.get_final_message()
        if completion.stop_reason == "refusal":
            extra_args = {**extra_args, "refusal": True}
        return query, runtime, env, [*messages, parse_response(completion)], extra_args
