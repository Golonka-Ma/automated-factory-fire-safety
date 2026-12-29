# ruff: noqa: E402
"""Closed loop with the LangGraph engine and the test-only oracle provider (D36); no Ollama is needed.


All four decision agents decide through the real LangGraph path (graph, tool loop, structured output); the
oracle answers with the Stage 1 decisions, so S1 and S2 must pass exactly like the deterministic engine. Needs
the broker (`docker compose up -d mosquitto`, nothing else running) and the `llm` extra.
"""

import json
import socket
from pathlib import Path

import pytest

pytest.importorskip("langgraph")


from firesafety.bench.expected import meta_path, read_log
from firesafety.bench.runner import run_one
from firesafety.common.config import Settings

pytestmark = pytest.mark.integration


ROOT = Path(__file__).resolve().parents[2]
SPEED = 10.0  # margin for the Python overhead of the LangGraph path at a single LLM slot


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Settings:
    # The bench passes the environment to the runtime it starts.
    monkeypatch.setenv("LLM_PROVIDER", "oracle")
    monkeypatch.delenv("LLM_AGENTS", raising=False)
    settings = Settings.from_env().model_copy(
        update={"config_dir": ROOT / "config", "scenarios_dir": ROOT / "scenarios", "runs_dir": tmp_path}
    )
    try:
        socket.create_connection((settings.mqtt_host, settings.mqtt_port), timeout=1.0).close()
    except OSError:
        pytest.skip(f"MQTT broker not reachable at {settings.mqtt_host}:{settings.mqtt_port}")
    return settings


@pytest.mark.parametrize(
    ("scenario_id", "agent_types"),
    [("S1", {"machine", "zone"}), ("S2", {"machine", "zone", "factory", "fire_support"})],
)
def test_oracle_closed_loop_passes_like_stage_1(settings: Settings, scenario_id: str, agent_types: set[str]):
    result = run_one(scenario_id, 1, "langgraph", SPEED, True, settings)
    runtime_log = settings.runs_dir / f"{result.run_id}.runtime.log"
    report = "\n".join(r.format() for r in result.results)
    assert result.passed, f"{result.run_id}:\n{report}\n{runtime_log.read_text('utf-8')[-3000:]}"

    traces = [payload for topic, payload in read_log(result.log_path) if topic.startswith("trace/")]
    llm = [t for t in traces if t.get("llm")]
    assert {t["src"].split(".")[0] for t in llm} == agent_types
    assert all(t["engine"] == "langgraph" for t in llm)
    assert all(t["llm"]["model"] == "oracle" and t["llm"]["tool_rounds"] == 1 for t in llm)
    assert not [t["error"] for t in traces if t.get("error")]
    assert not [t["guard_rejections"] for t in traces if t.get("guard_rejections")]
    meta = json.loads(meta_path(result.log_path).read_text("utf-8"))
    assert meta["model"] == "oracle"
