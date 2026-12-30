# ruff: noqa: E402
"""LangGraph deciders of all four agent types (P9): configuration, prompts, renderers and decisions.


No model server is needed: answers come from an in-memory HTTP transport or from the oracle provider.
"""

import json
from hashlib import sha256
from pathlib import Path

import pytest

pytest.importorskip("langgraph")


import httpx
import yaml
from langchain_ollama import ChatOllama
from pydantic import ValidationError

from firesafety.agents.decision.llm.deciders import SPECS, LangGraphDecider
from firesafety.agents.decision.llm.prompts import load_prompt
from firesafety.agents.memory import AgentMemory
from firesafety.common.config import LLM_AGENT_TYPES, load_config, load_llm_config
from firesafety.common.messages import LlmTraceInfo
from helpers.contexts import CASES, mctx

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
APP = load_config(CONFIG_DIR)
LLM = load_llm_config(CONFIG_DIR, {})
CASE_PARAMS = [(agent, ctx) for agent, cases in CASES.items() for _, ctx in cases]
CASE_IDS = [f"{agent}-{name}" for agent, cases in CASES.items() for name, _ in cases]


def scripted_model(reply):
    """A real Ollama client whose HTTP transport answers with `reply(request_body)` (the message content)."""
    requests = []

    async def handle(request):
        body = json.loads(request.content)
        requests.append(body)
        data = {
            "model": LLM.model,
            "created_at": "2026-01-01T00:00:00Z",
            "message": {"role": "assistant", "content": reply(body)},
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


def test_agents_and_provider_settings():
    assert load_llm_config(CONFIG_DIR, {}).agents == list(LLM_AGENT_TYPES)
    assert load_llm_config(CONFIG_DIR, {"LLM_AGENTS": "zone, factory"}).agents == ["zone", "factory"]
    assert load_llm_config(CONFIG_DIR, {"LLM_PROVIDER": "oracle"}).provider == "oracle"
    with pytest.raises(ValidationError):
        load_llm_config(CONFIG_DIR, {"LLM_AGENTS": "zone,robot"})


@pytest.mark.parametrize("agent", LLM_AGENT_TYPES)
def test_prompt_is_complete_and_hashed(agent):
    prompt, digest = load_prompt(agent, APP.rules)
    assert digest == sha256(prompt.encode()).hexdigest()
    assert "{" not in prompt and "}" not in prompt
    assert "## Mandatory" in prompt


def test_prompt_numbers_follow_the_rules():
    rules = APP.rules
    machine, _ = load_prompt("machine", rules)
    assert f"above {rules.critical.h2:g} ppm" in machine
    o3 = rules.machine_indicators.o3
    assert f"| o3 | ppb | {o3.notice:g} | {o3.warning:g} |" in machine
    assert "| h2 | ppm | " in machine and " | none |" in machine
    factory, digest = load_prompt("factory", rules)
    assert f"{rules.factory.a4_countdown_s:g} second countdown" in factory
    longer = rules.model_copy(update={"factory": rules.factory.model_copy(update={"a4_countdown_s": 45})})
    changed, changed_digest = load_prompt("factory", longer)
    assert "45 second countdown" in changed and changed_digest != digest


@pytest.mark.parametrize(("agent", "ctx"), CASE_PARAMS, ids=CASE_IDS)
def test_renderer_keeps_every_field(agent, ctx):
    data = yaml.safe_load(SPECS[agent].render(ctx))
    assert set(data) == set(ctx.model_dump())


def test_machine_renderer_names_units_and_keeps_precision():
    data = yaml.safe_load(SPECS["machine"].render(mctx(h2=50.04)))
    assert data["features"]["h2_ppm"] == 50.04
    assert data["features"]["t_max_c"] == "n/a"
    assert "phase_asymmetry_pct" in data["features"]


@pytest.mark.parametrize(("agent", "ctx"), CASE_PARAMS, ids=CASE_IDS)
async def test_scripted_answer_becomes_the_agent_proposal(agent, ctx):
    expected = SPECS[agent].deterministic(ctx)
    model, requests = scripted_model(lambda body: expected.model_dump_json())
    decider = LangGraphDecider(agent, APP, LLM.model_copy(update={"tools": False}), model=model)
    result = await decider.decide(ctx, AgentMemory(60).view())
    assert type(result.proposal) is SPECS[agent].proposal
    assert result.proposal == expected
    info = LlmTraceInfo.model_validate(result.meta["llm"])
    assert (info.model, info.prompt_hash, info.retries) == (LLM.model, decider.prompt_hash, 0)
    (request,) = requests
    assert request["format"]["type"] == "object" and not request.get("tools")
    assert request["messages"][1]["content"] == SPECS[agent].render(ctx)


@pytest.mark.parametrize(("agent", "ctx"), CASE_PARAMS, ids=CASE_IDS)
async def test_oracle_follows_stage_1_through_the_tool_loop(agent, ctx):
    config = LLM.model_copy(update={"provider": "oracle", "tools": True})
    decider = LangGraphDecider(agent, APP, config)
    memory = AgentMemory(60)
    memory.event(10.0, "ack", "sample ack")
    result = await decider.decide(ctx, memory.view())
    assert result.proposal == SPECS[agent].deterministic(ctx)
    info = LlmTraceInfo.model_validate(result.meta["llm"])
    assert (info.model, info.tool_rounds, info.retries) == ("oracle", 1, 0)
