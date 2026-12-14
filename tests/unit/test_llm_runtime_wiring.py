# ruff: noqa: E402
"""Runtime wiring of the interim LangGraph engine (D39): LLM zone decider, deterministic others."""

from pathlib import Path

import pytest

pytest.importorskip("langgraph")


from firesafety.agents.decision.deterministic.factory import DeterministicFactoryDecider
from firesafety.agents.decision.deterministic.machine import DeterministicMachineDecider
from firesafety.agents.decision.llm.deciders import LangGraphZoneDecider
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


def test_langgraph_deciders_replace_only_the_zone() -> None:
    selected = deciders(DecisionEngine.LANGGRAPH, CONFIG, SETTINGS)
    assert isinstance(selected.zone, LangGraphZoneDecider)
    assert isinstance(selected.machine, DeterministicMachineDecider)
    assert isinstance(selected.factory, DeterministicFactoryDecider)
    with pytest.raises(ValueError):
        deciders(DecisionEngine.LANGGRAPH)


def test_trace_engine_labels_follow_the_decider() -> None:
    built = build_agents(FakeBus(), SimClock(), CONFIG, SETTINGS)
    agents = [a for a in built if isinstance(a, DecisionAgent)]
    zones = [a for a in agents if isinstance(a, ZoneAgent)]
    others = [a for a in agents if not isinstance(a, ZoneAgent)]
    assert len(zones) == len(CONFIG.topology.blocks)
    assert all(a.engine == DecisionEngine.LANGGRAPH for a in zones)
    assert others and all(a.engine == DecisionEngine.DETERMINISTIC for a in others)
