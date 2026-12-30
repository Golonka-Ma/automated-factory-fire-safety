# ruff: noqa: E402
"""One real decision per new LangGraph decider (machine, factory, fire support) on a local Ollama model.


Skipped when Ollama or the configured model is not available. Prints the model's proposal next to the Stage 1
decision; only validity is asserted, because the model's judgment is a result, not a bug.
"""

import json
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import pytest

pytest.importorskip("langgraph")


from firesafety.agents.decision.llm.deciders import SPECS, LangGraphDecider
from firesafety.agents.memory import AgentMemory
from firesafety.common.config import load_config, load_llm_config
from firesafety.common.messages import LlmTraceInfo
from helpers.contexts import CASES

pytestmark = pytest.mark.llm
CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
SMOKE = [("machine", "two-warnings"), ("factory", "propagation"), ("fire_support", "brief")]


@pytest.mark.parametrize(("agent", "case"), SMOKE, ids=[a for a, _ in SMOKE])
async def test_real_decision(agent: str, case: str) -> None:
    config = load_llm_config(CONFIG_DIR).model_copy(update={"tools": False})
    try:
        with urlopen(f"{config.base_url.rstrip('/')}/api/tags", timeout=3) as response:
            tags = {entry["name"] for entry in json.load(response)["models"]}
    except (TimeoutError, URLError) as exc:
        pytest.skip(f"Ollama unavailable at {config.base_url}: {exc}")
    if config.model not in tags:
        pytest.skip(f"Model {config.model} is missing at {config.base_url}")

    ctx = dict(CASES[agent])[case]
    decider = LangGraphDecider(agent, load_config(CONFIG_DIR), config)
    started = time.perf_counter()
    result = await decider.decide(ctx, AgentMemory(60).view())
    elapsed = time.perf_counter() - started
    assert type(result.proposal) is SPECS[agent].proposal
    LlmTraceInfo.model_validate(result.meta["llm"])
    reference = SPECS[agent].deterministic(ctx)
    print(f"\n{agent} {config.model} wall_s={elapsed:.3f}")
    print(f"  LLM:     {result.proposal.model_dump_json()}")
    print(f"  Stage 1: {reference.model_dump_json()}")
