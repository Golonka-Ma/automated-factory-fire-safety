"""Readers and Diagnostic Agent in the real runtime (`docker compose up -d mosquitto`).

Skipped when the broker is not reachable.
"""

import json
import socket
from pathlib import Path

import pytest

from firesafety.bench.expected import read_log
from firesafety.bench.runner import run_one
from firesafety.common import topics
from firesafety.common.config import Settings

pytestmark = pytest.mark.integration


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def settings() -> Settings:
    settings = Settings.from_env().model_copy(
        update={"config_dir": ROOT / "config", "scenarios_dir": ROOT / "scenarios"}
    )
    try:
        socket.create_connection((settings.mqtt_host, settings.mqtt_port), timeout=1.0).close()
    except OSError:
        pytest.skip(f"MQTT broker not reachable at {settings.mqtt_host}:{settings.mqtt_port}")
    return settings


def test_s3_verdicts(settings: Settings, tmp_path: Path) -> None:
    run_settings = settings.model_copy(update={"runs_dir": tmp_path})
    result = run_one("S3", 1, "deterministic", 20.0, agents=True, settings=run_settings)
    assert result.sim_exit_code == 0, (tmp_path / f"{result.run_id}.simulator.log").read_text("utf-8")
    verdict_items = [r for r in result.results if r.section == "must" and r.item.type == "verdict"]
    assert len(verdict_items) == 2
    for item in verdict_items:
        assert item.status == "OK", item.format()


def test_dead_sensor_is_detected(settings: Settings, tmp_path: Path) -> None:
    scenarios = tmp_path / "scenarios"
    scenarios.mkdir()
    s1 = json.loads((ROOT / "scenarios" / "s1_arc_fault.json").read_text(encoding="utf-8"))
    s1["faults"] = [{"t": 60, "node": "B1.SZ-07.T2", "type": "dead"}]
    (scenarios / "s1.json").write_text(json.dumps(s1), encoding="utf-8")
    run_settings = settings.model_copy(update={"runs_dir": tmp_path / "runs", "scenarios_dir": scenarios})

    result = run_one("S1", 1, "deterministic", 20.0, agents=True, settings=run_settings)
    assert result.sim_exit_code == 0
    verdicts = [
        (p["sim_time"], p["verdict"])
        for t, p in read_log(result.log_path)
        if t == topics.health_verdict("B1.SZ-07.T2")
    ]
    dead_times = [t for t, v in verdicts if v == "DEAD"]
    assert dead_times, f"no DEAD verdict: {verdicts}"
    assert 70.0 <= dead_times[0] <= 80.0
