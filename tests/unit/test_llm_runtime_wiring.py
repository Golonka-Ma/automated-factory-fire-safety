# ruff: noqa: E402
"""Runtime wiring of the LangGraph engine (D40): LLM deciders for the agent types in `llm.yaml` `agents`."""

from pathlib import Path

import pytest

pytest.importorskip("langgraph")


from firesafety.agents.decision.deterministic.factory import DeterministicFactoryDecider
from firesafety.agents.decision.deterministic.fire_support import DeterministicFireSupportDecider
from firesafety.agents.decision.deterministic.machine import DeterministicMachineDecider
from firesafety.agents.decision.factory import FactoryAgent
from firesafety.agents.decision.llm.deciders import LangGraphDecider
from firesafety.agents.decision.shell import DecisionAgent
from firesafety.agents.decision.zone import ZoneAgent
from firesafety.common.clock import SimClock
from firesafety.common.config import Settings, load_config
from firesafety.common.enums import DecisionEngine
from firesafety.common.mqtt import FakeBus
from firesafety.runtime.registry import build_agents, deciders

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
CONFIG = load_config(CONFIG_DIR)
SETTINGS = Settings(config_dir=CONFIG_DIR, decision_engine=DecisionEngine.LANGGRAPH)
LANGGRAPH, DETERMINISTIC = DecisionEngine.LANGGRAPH, DecisionEngine.DETERMINISTIC


def test_all_four_deciders_share_one_llm_slot(monkeypatch):
    monkeypatch.delenv("LLM_AGENTS", raising=False)
    selected = deciders(LANGGRAPH, CONFIG, SETTINGS)
    assert all(isinstance(d, LangGraphDecider) for d in selected)
    assert [d.agent_type for d in selected] == ["machine", "zone", "factory", "fire_support"]
    assert len({id(d.semaphore) for d in selected}) == 1
    with pytest.raises(ValueError):
        deciders(LANGGRAPH)


def test_agent_types_outside_the_list_stay_deterministic(monkeypatch):
    monkeypatch.setenv("LLM_AGENTS", "zone")
    selected = deciders(LANGGRAPH, CONFIG, SETTINGS)
    assert isinstance(selected.zone, LangGraphDecider)
    assert isinstance(selected.machine, DeterministicMachineDecider)
    assert isinstance(selected.factory, DeterministicFactoryDecider)
    assert isinstance(selected.fire_support, DeterministicFireSupportDecider)


def test_trace_engine_labels_follow_the_decider(monkeypatch):
    monkeypatch.setenv("LLM_AGENTS", "zone,factory")
    built = build_agents(FakeBus(), SimClock(), CONFIG, SETTINGS)
    agents = [a for a in built if isinstance(a, DecisionAgent)]
    on_llm = [a for a in agents if isinstance(a, ZoneAgent | FactoryAgent)]
    others = [a for a in agents if not isinstance(a, ZoneAgent | FactoryAgent)]
    assert len(on_llm) == len(CONFIG.topology.blocks) + 1
    assert all(a.engine == LANGGRAPH for a in on_llm)
    assert others and all(a.engine == DETERMINISTIC for a in others)
