# ruff: noqa: E402
# Skip this module before importing the optional LLM stack.
import asyncio
import json
from pathlib import Path

import pytest

pytest.importorskip("langgraph")

import httpx
from langchain_ollama import ChatOllama

from firesafety.agents.decision.contracts import DecisionError
from firesafety.agents.decision.llm.deciders import LangGraphZoneDecider
from firesafety.agents.memory import AgentMemory
from firesafety.bench.__main__ import main as bench_main
from firesafety.bench.expected import meta_path
from firesafety.common.config import load_config, load_llm_config
from firesafety.common.enums import RiskLevel
from firesafety.common.messages import LlmTraceInfo
from helpers.contexts import ms, zctx

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
APP = load_config(CONFIG_DIR)
LLM = load_llm_config(CONFIG_DIR, {})
CTX = zctx(machine=ms(RiskLevel.WARNING))
PROPOSAL = {"next_state": "PREVENTION", "commands": [], "reason": "Zone risk is WARNING."}


def scripted_model(reply):
    """Return a real Ollama client and the requests captured by its in-memory HTTP transport."""
    requests = []

    async def handle(request):
        body = json.loads(request.content)
        requests.append(body)
        message = await reply(body, len(requests))
        data = {
            "model": LLM.model,
            "created_at": "2026-01-01T00:00:00Z",
            "message": {"role": "assistant", **message},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 8,
            "eval_count": 3,
        }
        return httpx.Response(200, json=data)

    model = ChatOllama(
        model=LLM.model,
        base_url="http://fixture.invalid",
        async_client_kwargs={"transport": httpx.MockTransport(handle)},
    )
    return model, requests


def scripted_decider(reply, **overrides):
    config = LLM.model_copy(update={"tools": False, **overrides})
    model, requests = scripted_model(reply)
    return LangGraphZoneDecider(APP, config, model=model), requests


@pytest.mark.parametrize("failures", [0, 1, 2])
async def test_parse_repair_and_token_accounting(failures):
    async def reply(body, call):
        assert body["format"]["type"] == "object"
        assert not body.get("tools")
        return {"content": "not json" if call <= failures else json.dumps(PROPOSAL)}

    decider, requests = scripted_decider(reply)
    if failures == 2:
        with pytest.raises(DecisionError):
            await decider.decide(CTX, AgentMemory(60).view())
        assert len(requests) == 2
        return
    result = await decider.decide(CTX, AgentMemory(60).view())
    assert result.proposal.model_dump(mode="json") == PROPOSAL
    info = LlmTraceInfo.model_validate(result.meta["llm"])
    assert (info.retries, info.tool_rounds) == (failures, 0)
    assert (info.input_tokens, info.output_tokens) == (8 * len(requests), 3 * len(requests))
    assert info.prompt_hash == decider.prompt_hash
    if failures:
        assert any("Correct your previous answer" in str(m["content"]) for m in requests[1]["messages"])


@pytest.mark.parametrize("round_limit", [1, 3])
async def test_tool_reads_per_invocation_memory(round_limit):
    async def reply(body, call):
        if call == 1:
            assert {t["function"]["name"] for t in body["tools"]} == {"get_history", "get_events"}
            function = {"name": "get_events", "arguments": {"window_s": 60}}
            return {"content": "", "tool_calls": [{"function": function}]}
        assert any(m["role"] == "tool" and "sample ack" in m["content"] for m in body["messages"])
        if body.get("tools"):
            return {"content": "Ready to decide."}
        return {"content": json.dumps(PROPOSAL)}

    decider, requests = scripted_decider(reply, tools=True, max_tool_rounds=round_limit)
    memory = AgentMemory(60)
    memory.event(10, "ack", "sample ack")
    decision = await decider.decide(CTX, memory.view())
    assert decision.meta["llm"]["tool_rounds"] == 1
    assert len(requests) == (2 if round_limit == 1 else 3)


async def test_timeout_and_release_of_slot():
    async def reply(body, call):
        if call == 1:
            await asyncio.Event().wait()
        return {"content": json.dumps(PROPOSAL)}

    decider, _ = scripted_decider(reply, timeout_s=0.25)
    with pytest.raises(DecisionError, match="timed out"):
        await decider.decide(CTX, AgentMemory(60).view())
    result = await decider.decide(CTX, AgentMemory(60).view())
    assert result.proposal.next_state.value == "PREVENTION"


async def test_concurrent_decisions_share_one_slot():
    entered, finish = asyncio.Event(), asyncio.Event()

    async def reply(body, call):
        entered.set()
        await finish.wait()
        return {"content": json.dumps(PROPOSAL)}

    decider, requests = scripted_decider(reply, max_concurrency=1)
    first = asyncio.create_task(decider.decide(CTX, AgentMemory(60).view()))
    await asyncio.wait_for(entered.wait(), timeout=5)
    second = asyncio.create_task(decider.decide(CTX, AgentMemory(60).view()))
    try:
        await asyncio.sleep(0)
        assert not second.done() and len(requests) == 1
    finally:
        finish.set()
        await asyncio.gather(first, second)
    assert len(requests) == 2


def test_zone_replay_cli_keeps_valid_disagreement_and_separate_model_outputs(tmp_path, monkeypatch):
    async def reply(body, call):
        assert not body.get("tools")
        return {"content": json.dumps(PROPOSAL)}

    def make_model(config):
        return scripted_model(reply)[0]

    monkeypatch.setattr("firesafety.agents.decision.llm.deciders.make_chat_model", make_model)
    monkeypatch.setenv("CONFIG_DIR", str(CONFIG_DIR))
    record = {
        "topic": "trace/zone.B1",
        "payload": {
            "run_id": "S1-test",
            "src": "zone.B1",
            "sim_time_triggered": 1.0,
            "context": CTX.model_dump(mode="json"),
            "proposal": {"next_state": "OBSERVATION", "reason": "Different reference."},
        },
    }
    log = tmp_path / "S1-test.jsonl"
    log.write_text(json.dumps(record) + "\n")
    meta_path(log).write_text(json.dumps({"scenario_id": "S1"}))
    (tmp_path / "runs.txt").write_text(f"{log}\n")
    args = [
        "replay",
        "--runs",
        str(tmp_path),
        "--agent",
        "zone",
        "--engine",
        "langgraph",
        "--scenarios",
        "S1",
        "--changes-only",
        "--limit",
        "1",
    ]
    models = ["qwen2.5:3b-instruct-q4_K_M", "qwen2.5:7b-instruct-q4_K_M"]
    for model in models:
        monkeypatch.setenv("LLM_MODEL", model)
        assert bench_main(args) == 0
    meta_files = sorted(tmp_path.glob("replay-*/replay.meta.json"))
    assert sorted(json.loads(f.read_text())["model"] for f in meta_files) == models
    for file in meta_files:
        text = (file.parent / "replay_zone_langgraph.md").read_text()
        assert "agreement: 0.0 %" in text and "Valid proposals: 1/1" in text
