"""Test-only LLM provider `oracle` (D36): an in-process stand-in for the Ollama server.

The LangGraph path runs unchanged (the real `ChatOllama` client, the graph, the tools and the structured
output); only the HTTP transport is replaced. With tools on, the first answer calls `get_events` once. The
final answer is the deterministic decision for the context, so a closed-loop run behaves like Stage 1 and fast
tests can check the whole wiring without a model server. Never used for comparison runs.
"""

import json
from collections.abc import Callable
from typing import Any

import httpx
from langchain_ollama import ChatOllama
from pydantic import BaseModel

ORACLE_MODEL = "oracle"


def _context_json(messages: list[dict[str, Any]]) -> str:
    """The context message: the first user message (the oracle provider renders the context as JSON)."""
    for message in messages:
        if message.get("role") == "user":
            return str(message.get("content", ""))
    raise ValueError("the request has no context message")


def oracle_model(context_model: type[BaseModel], decide: Callable[[Any], BaseModel]) -> ChatOllama:
    async def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        messages = body.get("messages", [])
        if body.get("tools"):
            if any(m.get("role") == "tool" for m in messages):
                message: dict[str, Any] = {"content": "Ready to decide."}
            else:
                call = {"function": {"name": "get_events", "arguments": {"window_s": 60}}}
                message = {"content": "", "tool_calls": [call]}
        else:
            ctx = context_model.model_validate_json(_context_json(messages))
            message = {"content": decide(ctx).model_dump_json()}
        data = {
            "model": ORACLE_MODEL,
            "created_at": "2026-01-01T00:00:00Z",
            "message": {"role": "assistant", **message},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 0,
            "eval_count": 0,
        }
        return httpx.Response(200, json=data)

    return ChatOllama(
        model=ORACLE_MODEL,
        base_url="http://oracle.invalid",
        async_client_kwargs={"transport": httpx.MockTransport(handle)},
    )
