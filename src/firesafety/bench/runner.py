"""Running scenarios as fresh subprocesses (PLAN §9.1).


For each (scenario, seed): create a run id, write `RUNS_DIR/<run_id>.meta.json`, start the recorder (and the
runtime) with `--run-id`, then the simulator with `--autostart --wait-for ...`. All processes exit by
themselves after the run; their output goes to `RUNS_DIR/<run_id>.<component>.log`. Then the run log is
checked against the scenario's expected items.
"""

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from firesafety.bench.expected import ItemResult, check, passed, read_log
from firesafety.common import ids
from firesafety.common.config import Settings
from firesafety.common.envelope import utc_now_iso
from firesafety.sim.scenario import load_scenario_by_id

HELPER_EXIT_TIMEOUT_S = 30.0
SIM_EXTRA_TIMEOUT_S = 120.0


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


def meta_path(log_path: Path) -> Path:
    return log_path.with_name(log_path.name.removesuffix(".jsonl") + ".meta.json")


def run_one(
    scenario_id: str, seed: int, engine: str, speed: float, agents: bool, settings: Settings
) -> RunResult:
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

    helpers = [spawn("recorder", "firesafety.recorder", "--run-id", run_id)]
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
    for out in outputs:
        out.close()

    entries = read_log(log_path) if log_path.exists() else []
    results = check(scenario, entries, run_id)
    return RunResult(run_id, scenario_id, seed, log_path, sim_exit_code, results)


def format_result(result: RunResult) -> str:
    status = "PASS" if result.passed else "FAIL"
    lines = [f"{status} {result.run_id} (simulator exit code {result.sim_exit_code}) log: {result.log_path}"]
    lines.extend(f"    {r.format()}" for r in result.results)
    return "\n".join(lines)
