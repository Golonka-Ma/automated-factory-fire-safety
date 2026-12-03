"""Global and crisis layer (P5) in the real runtime (`docker compose up -d mosquitto`).

Skipped when the broker is not reachable. The `slow` batch runs S0, S2 and S2-veto with seeds 1-5
(~25 min); the S1, S3, S4 regression batch is in `test_local_layer_runner.py`.
"""

import socket
from pathlib import Path

import pytest

from firesafety.bench.expected import read_log
from firesafety.bench.runner import RunResult, run_one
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


def _run(settings: Settings, tmp_path: Path, scenario_id: str, seed: int, speed: float) -> RunResult:
    run_settings = settings.model_copy(update={"runs_dir": tmp_path})
    return run_one(scenario_id, seed, "deterministic", speed, agents=True, settings=run_settings)


def _assert_passed(result: RunResult, runs_dir: Path) -> None:
    sim_log = runs_dir / f"{result.run_id}.simulator.log"
    assert result.sim_exit_code == 0, sim_log.read_text("utf-8")
    report = "\n".join(r.format() for r in result.results)
    assert result.passed, f"{result.run_id}:\n{report}"
    rejections = [
        (payload["src"], payload["sim_time"], payload["guard_rejections"])
        for topic, payload in read_log(result.log_path)
        if topic.startswith("trace/") and payload["guard_rejections"]
    ]
    assert not rejections, f"guard rejections in {result.run_id}: {rejections[:5]}"


def test_s2_seed_1(settings: Settings, tmp_path: Path) -> None:
    result = _run(settings, tmp_path, "S2", 1, 20.0)
    _assert_passed(result, tmp_path)


@pytest.mark.slow
@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
@pytest.mark.parametrize("scenario_id", ["S0", "S2", "S2-veto"])
def test_global_layer_batch(settings: Settings, tmp_path: Path, scenario_id: str, seed: int) -> None:
    result = _run(settings, tmp_path, scenario_id, seed, 10.0)
    _assert_passed(result, tmp_path)
