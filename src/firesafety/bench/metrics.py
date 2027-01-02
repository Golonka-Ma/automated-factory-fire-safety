"""Per-run metrics from a run log (PLAN §9.2).

The input is `RUNS_DIR/<run_id>.jsonl` with its `.meta.json`; the output is one `RunMetrics` per run, which
`report.py` writes as a CSV row and aggregates per scenario x engine x model.
"""

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from firesafety.agents.decision.guards import MIN_CONFIRMATION_SOURCES
from firesafety.bench.expected import LogEntry, check, command_matches, meta_path, read_log
from firesafety.common import topics
from firesafety.common.topics import TopicKind
from firesafety.sim.scenario import Scenario, load_scenario_by_id

AGENT_TYPES = ("machine", "zone", "factory", "fire_support")


def agent_type(agent_id: str) -> str | None:
    """Decision agent type of an agent id (`machine.B1.SZ-07` -> `machine`), None for other agents."""
    kind = agent_id.split(".", 1)[0]
    return kind if kind in AGENT_TYPES else None


def percentile(values: list[float], q: float) -> float | None:
    """`q`-th percentile with linear interpolation between ranks (as numpy); None without values."""
    if not values:
        return None
    data = sorted(values)
    position = (len(data) - 1) * q / 100.0
    low, high = math.floor(position), math.ceil(position)
    return data[low] + (data[high] - data[low]) * (position - low)


@dataclass
class RunMetrics:
    run_id: str
    scenario_id: str
    seed: int
    engine: str
    model: str
    speed: float
    duration_s: float
    sim_exit_code: int | None
    must_total: int
    must_hit: int
    missed: list[str]  # `must` items that never occurred
    violations: list[str]
    delays: dict[str, float | None]
    commands: dict[str, int]
    unexpected_commands: int
    first_command_at: float | None
    first_prevention_at: float | None
    first_escalation_at: float | None
    guard_rejections: int
    low_confirmation_suppressions: int
    decision_errors: int
    llm_retries: int = 0
    llm_input_tokens: int = 0
    llm_output_tokens: int = 0
    llm_tool_rounds: int = 0
    mandatory_violations: int | None = None  # evaluated from phase P9 on
    wall_ms: dict[str, list[float]] = field(default_factory=dict)
    sim_latency_s: dict[str, list[float]] = field(default_factory=dict)
    suite: str = "baseline"
    early: list[str] = field(default_factory=list)  # first occurrence before the window
    late: list[str] = field(default_factory=list)  # first occurrence after the window

    @property
    def passed(self) -> bool:
        exit_ok = self.sim_exit_code in (None, 0)
        return exit_ok and self.must_hit == self.must_total and not self.violations

    @property
    def commands_total(self) -> int:
        return sum(self.commands.values())

    def row(self) -> dict[str, Any]:
        """Flat CSV row; nested values are JSON, lists are joined with `;`."""
        row: dict[str, Any] = {
            "run_id": self.run_id,
            "scenario_id": self.scenario_id,
            "suite": self.suite,
            "seed": self.seed,
            "engine": self.engine,
            "model": self.model,
            "speed": self.speed,
            "sim_exit_code": self.sim_exit_code,
            "passed": self.passed,
            "must_hit": self.must_hit,
            "must_total": self.must_total,
            "must_not_violations": len(self.violations),
            "early": "; ".join(self.early),
            "late": "; ".join(self.late),
            "missed": "; ".join(self.missed),
            "violations": "; ".join(self.violations),
            "delays": json.dumps(self.delays),
            "commands": json.dumps(self.commands, sort_keys=True),
            "commands_total": self.commands_total,
            "unexpected_commands": self.unexpected_commands,
            "first_command_at": self.first_command_at,
            "first_prevention_at": self.first_prevention_at,
            "first_escalation_at": self.first_escalation_at,
            "guard_rejections": self.guard_rejections,
            "low_confirmation_suppressions": self.low_confirmation_suppressions,
            "mandatory_violations": self.mandatory_violations,
            "decision_errors": self.decision_errors,
            "llm_retries": self.llm_retries,
            "llm_input_tokens": self.llm_input_tokens,
            "llm_output_tokens": self.llm_output_tokens,
            "llm_tool_rounds": self.llm_tool_rounds,
        }
        for kind in AGENT_TYPES:
            wall = self.wall_ms.get(kind, [])
            sim = self.sim_latency_s.get(kind, [])
            row[f"{kind}_decisions"] = len(wall)
            row[f"{kind}_wall_p50_ms"] = _round(percentile(wall, 50))
            row[f"{kind}_wall_p95_ms"] = _round(percentile(wall, 95))
            row[f"{kind}_sim_latency_mean_s"] = _round(sum(sim) / len(sim) if sim else None)
        return row


def _round(value: float | None, digits: int = 3) -> float | None:
    return None if value is None else round(value, digits)


def _parse(topic: str) -> topics.TopicInfo | None:
    try:
        return topics.parse(topic)
    except ValueError:
        return None


def _low_confirmation_suppressions(trace: dict[str, Any]) -> int:
    """Zone suppressions accepted by the guards although the machine had fewer than 2 sources."""
    proposal = trace.get("proposal") or {}
    machines = (trace.get("context") or {}).get("machines") or {}
    rejected = " ".join(trace.get("guard_rejections") or [])
    count = 0
    for command in proposal.get("commands") or []:
        machine = command.get("machine_id")
        if command.get("action") != "suppress" or f"suppress({machine})" in rejected:
            continue
        sources = (machines.get(machine) or {}).get("confirmation") or []
        if len(sources) < MIN_CONFIRMATION_SOURCES:
            count += 1
    return count


def run_metrics(log: list[LogEntry], meta: dict[str, Any], scenario: Scenario) -> RunMetrics:
    """Metrics of one run; only messages of `meta["run_id"]` are used."""
    run_id = str(meta.get("run_id", ""))
    if run_id:
        log = [(t, p) for t, p in log if p.get("run_id") == run_id]
    results = check(scenario, log)
    must = [r for r in results if r.section == "must"]
    delays: dict[str, float | None] = {}
    for r in must:
        start = r.item.within[0] if r.item.within else 0.0
        delays[r.item.describe()] = None if r.time is None else round(r.time - start, 3)
    command_items = [r.item for r in must if r.item.type == "command"]

    commands: dict[str, int] = {}
    unexpected = 0
    first_command: float | None = None
    first_state: dict[str, float] = {}
    rejections = low_confirmation = errors = 0
    llm_totals = {"retries": 0, "input_tokens": 0, "output_tokens": 0, "tool_rounds": 0}
    wall: dict[str, list[float]] = {}
    sim_latency: dict[str, list[float]] = {}
    for topic, payload in log:
        info = _parse(topic)
        if info is None:
            continue
        t = float(payload.get("sim_time", 0.0))
        if info.kind == TopicKind.CMD:
            name = "hvac_mode" if info.subject == "hvac" else str(info.action)
            commands[name] = commands.get(name, 0) + 1
            if not any(command_matches(item, info) for item in command_items):
                unexpected += 1
            if first_command is None:
                first_command = t
        elif info.kind == TopicKind.BLOCK_STATUS:
            state = payload.get("system_state")
            if state in ("PREVENTION", "ESCALATION"):
                first_state.setdefault(str(state), t)
        elif info.kind == TopicKind.TRACE:
            rejections += len(payload.get("guard_rejections") or [])
            errors += 1 if payload.get("error") else 0
            for key in llm_totals:
                llm_totals[key] += int((payload.get("llm") or {}).get(key, 0))
            kind = agent_type(str(payload.get("src", "")))
            if kind is None:
                continue
            wall.setdefault(kind, []).append(float(payload.get("wall_ms", 0.0)))
            applied = float(payload.get("sim_time_applied", 0.0))
            triggered = float(payload.get("sim_time_triggered", applied))
            sim_latency.setdefault(kind, []).append(applied - triggered)
            if kind == "zone":
                low_confirmation += _low_confirmation_suppressions(payload)

    exit_code = meta.get("sim_exit_code")
    return RunMetrics(
        run_id=run_id,
        scenario_id=str(meta.get("scenario_id", scenario.scenario_id)),
        seed=int(meta.get("seed", 0)),
        engine=str(meta.get("engine", "")),
        model=str(meta.get("model") or "-"),
        speed=float(meta.get("speed", 0.0)),
        duration_s=scenario.duration_s,
        sim_exit_code=None if exit_code is None else int(exit_code),
        must_total=len(must),
        must_hit=sum(r.status == "OK" for r in must),
        missed=[r.item.describe() for r in must if r.status == "MISSED"],
        violations=[r.item.describe() for r in results if r.section == "must_not" and r.status != "OK"],
        delays=delays,
        commands=commands,
        unexpected_commands=unexpected,
        first_command_at=first_command,
        first_prevention_at=first_state.get("PREVENTION"),
        first_escalation_at=first_state.get("ESCALATION"),
        guard_rejections=rejections,
        low_confirmation_suppressions=low_confirmation,
        decision_errors=errors,
        llm_retries=llm_totals["retries"],
        llm_input_tokens=llm_totals["input_tokens"],
        llm_output_tokens=llm_totals["output_tokens"],
        llm_tool_rounds=llm_totals["tool_rounds"],
        wall_ms=wall,
        sim_latency_s=sim_latency,
        suite=scenario.suite,
        early=[r.item.describe() for r in must if r.status == "EARLY"],
        late=[r.item.describe() for r in must if r.status == "LATE"],
    )


def load_run(log_path: Path, scenarios_dir: Path) -> RunMetrics:
    """Metrics of the run stored in `log_path` (the scenario comes from the `.meta.json` file)."""
    meta_file = meta_path(log_path)
    meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}
    meta.setdefault("run_id", log_path.name.removesuffix(".jsonl"))
    if "scenario_id" not in meta:
        raise ValueError(f"{meta_file} does not name the scenario")
    scenario = load_scenario_by_id(meta["scenario_id"], scenarios_dir)
    log = read_log(log_path) if log_path.exists() else []
    return run_metrics(log, meta, scenario)
