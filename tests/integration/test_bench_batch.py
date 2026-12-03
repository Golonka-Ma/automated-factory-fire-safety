"""Bench batch and replay (P6) against a real broker (`docker compose up -d mosquitto`).

`test_deterministic_baseline_batch` (~1.5 h) writes the reference batch `RESULTS_DIR/det-baseline` (it is
recreated on every run); the replay tests use it and skip when it is missing.
"""

import csv
import shutil
import socket
from pathlib import Path

import pytest

from firesafety.bench.replay import agreement, run_replay, write_replay
from firesafety.bench.runner import batch_runs, run_batch
from firesafety.common.config import Settings
from firesafety.common.enums import DecisionEngine
from firesafety.runtime.registry import deciders

pytestmark = pytest.mark.integration


ROOT = Path(__file__).resolve().parents[2]
BATCH = "det-baseline"
SCENARIOS = ["S0", "S1", "S2", "S2-veto", "S3", "S4"]
SEEDS = list(range(1, 11))


def _settings() -> Settings:
    return Settings.from_env().model_copy(
        update={
            "config_dir": ROOT / "config",
            "scenarios_dir": ROOT / "scenarios",
            "runs_dir": ROOT / "runs",
            "results_dir": ROOT / "results",
        }
    )


@pytest.mark.slow
def test_deterministic_baseline_batch() -> None:
    settings = _settings()
    try:
        socket.create_connection((settings.mqtt_host, settings.mqtt_port), timeout=1.0).close()
    except OSError:
        pytest.skip(f"MQTT broker not reachable at {settings.mqtt_host}:{settings.mqtt_port}")
    batch_dir = settings.results_dir / BATCH
    shutil.rmtree(batch_dir, ignore_errors=True)

    results = run_batch(SCENARIOS, SEEDS, "deterministic", 10.0, True, settings, BATCH)
    failed = [r.run_id for r in results if not r.passed]
    assert not failed, f"failed runs: {failed}"
    assert (batch_dir / "summary.md").exists()
    with (batch_dir / "runs.csv").open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == len(SCENARIOS) * len(SEEDS)
    assert all(row["passed"] == "True" and row["guard_rejections"] == "0" for row in rows)


@pytest.mark.slow
@pytest.mark.parametrize("agent", ["machine", "zone", "factory"])
def test_deterministic_replay_agrees(agent: str) -> None:
    batch_dir = _settings().results_dir / BATCH
    logs = [path for path in batch_runs(batch_dir) if path.exists()]
    if not logs:
        pytest.skip(f"batch {BATCH} is missing: run test_deterministic_baseline_batch first")
    decider = getattr(deciders(DecisionEngine.DETERMINISTIC), agent)
    rows = run_replay(logs, agent, decider)
    write_replay(rows, batch_dir, agent, "deterministic")
    assert rows
    assert agreement(rows) == 1.0
