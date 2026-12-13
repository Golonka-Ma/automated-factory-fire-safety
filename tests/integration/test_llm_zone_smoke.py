# ruff: noqa: E402
# Skip this module before importing the optional LLM stack.
import json
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import pytest

pytest.importorskip("langgraph")

from firesafety.agents.decision.contracts import ZoneProposal
from firesafety.agents.decision.llm.deciders import LangGraphZoneDecider
from firesafety.agents.memory import AgentMemory
from firesafety.common.config import load_config, load_llm_config
from firesafety.common.enums import RiskLevel
from firesafety.common.messages import LlmTraceInfo
from helpers.contexts import ms, zctx

pytestmark = pytest.mark.llm
CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


@pytest.mark.parametrize("tools_enabled", [False, True], ids=["replay", "tools"])
async def test_real_zone_decision(tools_enabled):
    config = load_llm_config(CONFIG_DIR).model_copy(update={"tools": tools_enabled})
    try:
        with urlopen(f"{config.base_url.rstrip('/')}/api/tags", timeout=3) as response:
            tags = {entry["name"] for entry in json.load(response)["models"]}
    except (TimeoutError, URLError) as exc:
        pytest.skip(f"Ollama unavailable at {config.base_url}: {exc}")
    if config.model not in tags:
        pytest.skip(f"Model {config.model} is missing at {config.base_url}")

    decider = LangGraphZoneDecider(load_config(CONFIG_DIR), config)
    ctx = zctx(machine=ms(RiskLevel.WARNING))
    started = time.perf_counter()
    result = await decider.decide(ctx, AgentMemory(60).view())
    elapsed = time.perf_counter() - started
    proposal = ZoneProposal.model_validate(result.proposal)
    meta = LlmTraceInfo.model_validate(result.meta["llm"])
    assert meta.model == config.model
    if not tools_enabled:
        assert meta.tool_rounds == 0
    print(f"{config.model} tools={tools_enabled} wall_s={elapsed:.3f} {proposal.model_dump_json()}")
