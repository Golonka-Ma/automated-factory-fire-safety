"""Running scenarios as fresh subprocesses (PLAN §9.1).

For each (scenario, seed): check that no other simulator, runtime or recorder is connected to the broker,
create a run id, write `RUNS_DIR/<run_id>.meta.json`, start the recorder (and the runtime) with `--run-id`,
then the simulator with `--autostart --wait-for ...`. All processes exit by themselves after the run; their
output goes to `RUNS_DIR/<run_id>.<component>.log`. Then the run log is checked against the scenario's
expected items.

A batch (`run_batch`) appends the log path of every run to `RESULTS_DIR/<batch>/runs.txt` and then writes
the report of all runs listed there, so several `bench run` calls (engines, models) can share one batch.
"""

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

from firesafety.bench.expected import ItemResult, check, meta_path, passed, read_log
from firesafety.bench.metrics import load_run
from firesafety.bench.report import write_report
from firesafety.common import ids, topics
from firesafety.common.config import Settings, load_llm_config
from firesafety.common.enums import DecisionEngine
from firesafety.common.envelope import utc_now_iso
from firesafety.common.mqtt import MqttBus, Payload, run_async
from firesafety.sim.scenario import load_scenario_by_id

HELPER_EXIT_TIMEOUT_S = 30.0
SIM_EXTRA_TIMEOUT_S = 120.0
# Idle simulators publish `sim/clock` and idle runtimes/recorders `sim/ready` every 1 s (wall).
FOREIGN_CHECK_S = 2.0


@dataclass
class RunResult:
    run_id: str
    scenario_id: str
    seed: int
    log_path: Path
    sim_exit_code: int
    results: list[ItemResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.sim_exit_code == 0 and passed(self.results)


def parse_seeds(text: str) -> list[int]:
    """`"3"` -> [3], `"1-5"` -> [1..5], `"1,4,7"` -> [1, 4, 7]."""
    seeds: list[int] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            low, high = (int(x) for x in part.split("-", 1))
            seeds.extend(range(low, high + 1))
        else:
            seeds.append(int(part))
    return seeds


class BrokerBusyError(RuntimeError):
    """Another simulator, runtime or recorder is connected to the broker."""


async def foreign_components(settings: Settings, wait_s: float) -> list[str]:
    seen: set[str] = set()

    async def remember(topic: str, payload: Payload) -> None:
        seen.add(f"{payload.get('src', '?')} on {topic}")

    async with MqttBus(settings.mqtt_host, settings.mqtt_port, "bench-check") as bus:
        await bus.subscribe(topics.SIM_CLOCK, remember)
        await bus.subscribe(topics.SIM_READY, remember)
        await asyncio.sleep(wait_s)
    return sorted(seen)


def check_broker_free(settings: Settings, wait_s: float = FOREIGN_CHECK_S) -> None:
    """Raise `BrokerBusyError` if a simulator, runtime or recorder is already publishing on the broker.

    A foreign `sim/clock` (e.g. the simulator of `docker compose up`) makes the agents of the run rebuild on
    every clock message, and a foreign runtime answers the run with a second set of agents.
    """
    found = run_async(foreign_components(settings, wait_s))
    if found:
        raise BrokerBusyError(
            f"other components are connected to the broker ({', '.join(found)}). "
            "Stop them before bench runs, e.g. `docker compose stop simulator runtime recorder`; "
            "leftover `python -m firesafety...` processes of an interrupted run must be ended too."
        )


def run_one(
    scenario_id: str, seed: int, engine: str, speed: float, agents: bool, settings: Settings
) -> RunResult:
    check_broker_free(settings)
    scenario = load_scenario_by_id(scenario_id, settings.scenarios_dir)
    run_id = ids.run_id(scenario_id, seed, engine)
    runs_dir = settings.runs_dir
    runs_dir.mkdir(parents=True, exist_ok=True)
    log_path = runs_dir / f"{run_id}.jsonl"
    meta = {
        "run_id": run_id,
        "scenario_id": scenario_id,
        "seed": seed,
        "engine": engine,
        "speed": speed,
        "agents": agents,
        "started": utc_now_iso(),
    }
    if engine == DecisionEngine.LANGGRAPH.value and agents:
        cfg = load_llm_config(settings.config_dir)  # the runtime inherits LLM_MODEL, LLM_PROVIDER, LLM_AGENTS
        meta["model"] = cfg.model if cfg.provider == "ollama" else cfg.provider
        meta["llm_agents"] = cfg.agents
    meta_path(log_path).write_text(json.dumps(meta, indent=2), encoding="utf-8")

    env = {
        **os.environ,
        "MQTT_HOST": settings.mqtt_host,
        "MQTT_PORT": str(settings.mqtt_port),
        "SIM_SPEED": str(speed),
        "DECISION_ENGINE": engine,
        "CONFIG_DIR": str(settings.config_dir),
        "SCENARIOS_DIR": str(settings.scenarios_dir),
        "RUNS_DIR": str(runs_dir),
    }
    outputs: list[IO[bytes]] = []

    def spawn(component: str, module: str, *args: str) -> subprocess.Popen[bytes]:
        out = (runs_dir / f"{run_id}.{component}.log").open("wb")
        outputs.append(out)
        command = [sys.executable, "-m", module, *args]
        return subprocess.Popen(command, env=env, stdout=out, stderr=subprocess.STDOUT)

    helpers: list[subprocess.Popen[bytes]] = []
    simulator: subprocess.Popen[bytes] | None = None
    try:
        helpers.append(spawn("recorder", "firesafety.recorder", "--run-id", run_id))
        wait_for = ["recorder"]
        if agents:
            helpers.append(spawn("runtime", "firesafety.runtime", "--run-id", run_id))
            wait_for.append("runtime")
        simulator = spawn(
            "simulator",
            "firesafety.sim",
            "--scenario", scenario_id,
            "--seed", str(seed),
            "--speed", str(speed),
            "--run-id", run_id,
            "--autostart",
            "--wait-for", ",".join(wait_for),
        )  # fmt: skip
        try:
            sim_exit_code = simulator.wait(timeout=scenario.duration_s / speed + SIM_EXTRA_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            simulator.kill()
            sim_exit_code = -1
        for proc in helpers:
            try:
                proc.wait(timeout=HELPER_EXIT_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=10)
    finally:
        # Also on errors and Ctrl+C: a leftover runtime or recorder would disturb every later run.
        for proc in [*helpers, *([simulator] if simulator is not None else [])]:
            if proc.poll() is None:
                proc.kill()
        for out in outputs:
            out.close()
    meta.update(sim_exit_code=sim_exit_code, finished=utc_now_iso())
    meta_path(log_path).write_text(json.dumps(meta, indent=2), encoding="utf-8")

    entries = read_log(log_path) if log_path.exists() else []
    results = check(scenario, entries, run_id)
    return RunResult(run_id, scenario_id, seed, log_path, sim_exit_code, results)


def default_batch_name() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S")


def batch_runs(batch_dir: Path) -> list[Path]:
    """Log paths listed in `<batch_dir>/runs.txt` (empty if the file does not exist)."""
    runs_file = batch_dir / "runs.txt"
    if not runs_file.exists():
        return []
    lines = runs_file.read_text(encoding="utf-8").splitlines()
    return [Path(line.strip()) for line in lines if line.strip()]


def run_batch(
    scenarios: list[str],
    seeds: list[int],
    engine: str,
    speed: float,
    agents: bool,
    settings: Settings,
    batch: str,
    on_result: Callable[[RunResult], None] | None = None,
) -> list[RunResult]:
    """Run every (scenario, seed), add the runs to the batch and write the batch report."""
    batch_dir = settings.results_dir / batch
    batch_dir.mkdir(parents=True, exist_ok=True)
    results: list[RunResult] = []
    for scenario_id in scenarios:
        for seed in seeds:
            result = run_one(scenario_id, seed, engine, speed, agents, settings)
            with (batch_dir / "runs.txt").open("a", encoding="utf-8") as fh:
                fh.write(f"{result.log_path}\n")
            results.append(result)
            if on_result is not None:
                on_result(result)
    metrics = [load_run(path, settings.scenarios_dir) for path in batch_runs(batch_dir) if path.exists()]
    write_report(metrics, batch_dir, batch)
    return results


def format_result(result: RunResult) -> str:
    status = "PASS" if result.passed else "FAIL"
    lines = [f"{status} {result.run_id} (simulator exit code {result.sim_exit_code}) log: {result.log_path}"]
    lines.extend(f"    {r.format()}" for r in result.results)
    return "\n".join(lines)
