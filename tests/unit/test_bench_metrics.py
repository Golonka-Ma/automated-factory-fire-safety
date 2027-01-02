"""Bench (P6): per-run metrics, batch report, open-loop replay."""

import csv
import json
import math
from pathlib import Path
from typing import Any

import pytest

from firesafety.agents.decision.contracts import DecisionError
from firesafety.agents.decision.deterministic.zone import DeterministicZoneDecider
from firesafety.agents.decision.zone import ZoneAgent
from firesafety.bench import report
from firesafety.bench.expected import meta_path
from firesafety.bench.metrics import RunMetrics, percentile, run_metrics
from firesafety.bench.replay import agreement, replay, sampled_traces, summary_markdown, write_replay
from firesafety.bench.report import aggregate, write_runs_csv
from firesafety.common import topics
from firesafety.common.clock import SimClock
from firesafety.common.config import load_config
from firesafety.common.enums import DecisionEngine, IsolationState, RiskLevel
from firesafety.common.envelope import make
from firesafety.common.messages import MachineFeatures, MachineStatus
from firesafety.common.mqtt import FakeBus
from firesafety.sim.scenario import Scenario

CONFIG = load_config(Path(__file__).resolve().parents[2] / "config")
RUN = "R1"


SCENARIO = Scenario.model_validate(
    {
        "scenario_id": "T1",
        "name": "test",
        "duration_s": 300,
        "expected": {
            "must": [
                {"type": "zone_state", "block": "B1", "value": "PREVENTION", "within": [85, 100]},
                {"type": "command", "action": "derate", "target": "B1.SZ-07", "within": [85, 100]},
                {"type": "command", "action": "isolate", "target": "B1.SZ-07", "within": [130, 140]},
            ],
            "must_not": [{"type": "zone_state", "value": "ESCALATION"}],
        },
    }
)
META = {
    "run_id": RUN,
    "scenario_id": "T1",
    "seed": 3,
    "engine": "deterministic",
    "speed": 10.0,
    "sim_exit_code": 0,
}


def _p(t: float, run_id: str = RUN, **fields: Any) -> dict[str, Any]:
    return {"sim_time": t, "run_id": run_id, **fields}


def _trace(src: str, t: float, wall_ms: float, applied: float | None = None, **fields: Any) -> tuple:
    payload = _p(
        t,
        src=src,
        sim_time_triggered=t,
        sim_time_applied=t if applied is None else applied,
        wall_ms=wall_ms,
        guard_rejections=fields.pop("guard_rejections", []),
        **fields,
    )
    return topics.trace(src), payload


SUPPRESS = {"action": "suppress", "machine_id": "SZ-07"}
LLM = {
    "model": "m",
    "prompt_hash": "h",
    "retries": 2,
    "input_tokens": 100,
    "output_tokens": 20,
    "tool_rounds": 1,
}
ONE_SOURCE = {"machines": {"SZ-07": {"confirmation": ["electrical"]}}}
LOG = [
    (topics.block_status("B1"), _p(1, system_state="OBSERVATION")),
    (topics.cmd_machine("B1", "M3", "derate"), _p(50, run_id="OTHER")),
    (topics.block_status("B1"), _p(90, system_state="PREVENTION")),
    (topics.cmd_machine("B1", "SZ-07", "derate"), _p(90)),
    (topics.cmd_hvac_mode("B1"), _p(91)),
    _trace("machine.B1.SZ-07", 100, 1.0, applied=100.5),
    _trace("machine.B1.SZ-07", 110, 3.0),
    (topics.cmd_machine("B1", "SZ-07", "isolate"), _p(150)),
    (topics.cmd_machine("B1", "SZ-07", "suppress"), _p(150)),
    _trace("zone.B1", 150, 2.0, proposal={"commands": [SUPPRESS]}, context=ONE_SOURCE),
    _trace(
        "zone.B1",
        151,
        4.0,
        proposal={"commands": [SUPPRESS]},
        context=ONE_SOURCE,
        guard_rejections=["G2: suppress(SZ-07): already issued in this incident"],
    ),
    _trace(
        "factory",
        200,
        5.0,
        error="timeout",
        llm=LLM,
    ),
    (topics.block_status("B1"), _p(210, system_state="ESCALATION")),
]


def test_percentile_interpolates_like_numpy() -> None:
    assert percentile([], 50) is None
    assert percentile([1.0, 3.0], 50) == 2.0
    assert math.isclose(percentile([1.0, 2.0, 3.0, 4.0], 95) or 0.0, 3.85)


def test_run_metrics_on_a_synthetic_log() -> None:
    m = run_metrics(LOG, META, SCENARIO)
    assert (m.must_hit, m.must_total, m.passed) == (2, 3, False)
    assert (m.early, m.missed) == ([], [])
    assert m.late == ["command target=B1.SZ-07 action=isolate within [130, 140]"]
    assert m.violations == ["zone_state value=ESCALATION"]
    assert list(m.delays.values()) == [5.0, 5.0, 20.0]  # the isolate came 20 s after its window opened
    assert m.commands == {"derate": 1, "hvac_mode": 1, "isolate": 1, "suppress": 1}
    assert m.unexpected_commands == 2  # hvac_mode and suppress match no `must` item
    assert (m.first_command_at, m.first_prevention_at, m.first_escalation_at) == (90, 90, 210)
    assert (m.guard_rejections, m.low_confirmation_suppressions, m.decision_errors) == (1, 1, 1)
    assert (m.llm_retries, m.llm_input_tokens, m.llm_output_tokens, m.llm_tool_rounds) == (2, 100, 20, 1)
    assert m.wall_ms == {"machine": [1.0, 3.0], "zone": [2.0, 4.0], "factory": [5.0]}
    row = m.row()
    assert (row["suite"], row["late"], row["missed"]) == ("baseline", m.late[0], "")
    assert (row["machine_decisions"], row["machine_wall_p50_ms"], row["machine_wall_p95_ms"]) == (2, 2.0, 2.9)
    assert row["machine_sim_latency_mean_s"] == 0.25
    assert row["fire_support_decisions"] == 0 and row["fire_support_wall_p50_ms"] is None
    assert json.loads(row["commands"])["derate"] == 1
    assert row["mandatory_violations"] is None


def _run(
    scenario: str,
    seed: int,
    must: tuple[int, int] = (0, 0),
    engine: str = "deterministic",
    model: str = "-",
    delays: dict[str, float | None] | None = None,
    commands: dict[str, int] | None = None,
    wall: list[float] | None = None,
) -> RunMetrics:
    hit, total = must
    return RunMetrics(
        run_id=f"{scenario}-{seed}-{engine}",
        scenario_id=scenario,
        seed=seed,
        engine=engine,
        model=model,
        speed=10.0,
        duration_s=1800.0 if total == 0 else 360.0,
        sim_exit_code=0,
        must_total=total,
        must_hit=hit,
        missed=["x"] * (total - hit),
        violations=[],
        delays=delays or {},
        commands=commands or {},
        unexpected_commands=0,
        first_command_at=None,
        first_prevention_at=None,
        first_escalation_at=None,
        guard_rejections=0,
        low_confirmation_suppressions=0,
        decision_errors=0,
        wall_ms={"machine": wall or []},
        sim_latency_s={"machine": [0.0] * len(wall or [])},
    )


RUNS = [
    _run("S1", 1, (5, 5), delays={"isolate": 1.0, "suppress": 2.0}, wall=[1.0, 2.0]),
    _run("S1", 2, (4, 5), delays={"isolate": 3.0, "suppress": None}, wall=[3.0]),
    _run("S0", 1, commands={"derate": 1}),
    _run("S0", 2),
    _run("S1", 1, (5, 5), engine="langgraph", model="qwen"),
]


def test_report_aggregates() -> None:
    groups = aggregate(RUNS)
    assert [(g.scenario_id, g.engine, g.model) for g in groups] == [
        ("S0", "deterministic", "-"),
        ("S1", "deterministic", "-"),
        ("S1", "langgraph", "qwen"),
    ]
    s0, s1, llm = groups
    assert (s0.runs, s0.passed, s0.false_actions_per_hour) == (2, 2, 1.0)
    assert (s1.runs, s1.passed, s1.must_hit, s1.must_total, s1.false_actions_per_hour) == (2, 1, 9, 10, None)
    assert s1.delays == {"isolate": [1.0, 3.0], "suppress": [2.0]}
    assert s1.wall_ms["machine"] == [1.0, 2.0, 3.0]
    assert llm.runs == 1

    text = report.summary_markdown(groups, "b1")
    assert "| S1 | baseline | deterministic | - | 2 | 50 % (1/2) | 90 % (9/10) | 0 | 0 | 1 |" in text
    assert "| S0 | baseline | deterministic | - | 2 | 100 % (2/2) | - | 0 | 0 | 0 |" in text
    assert "| S1 | deterministic | - | isolate | 2/2 | 2.0 | 1.4 |" in text
    assert "| S1 | deterministic | - | machine | 3 | 2.00 | 2.90 | 0.00 |" in text


def test_runs_csv(tmp_path: Path) -> None:
    path = tmp_path / "b1" / "runs.csv"
    write_runs_csv(RUNS, path)
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert [r["run_id"] for r in rows] == [r.run_id for r in RUNS]
    assert rows[1]["passed"] == "False" and rows[1]["machine_wall_p50_ms"] == "3.0"


# Replay


async def _zone_traces() -> list[dict[str, Any]]:
    """Traces of a real Zone Agent: entry into PREVENTION (derate), then isolate and suppress."""
    bus, clock = FakeBus(), SimClock()
    clock.run_id = RUN
    zone = ZoneAgent("B1", DeterministicZoneDecider(), bus, clock, CONFIG, DecisionEngine.DETERMINISTIC)
    await zone.start()
    steps = [(90.0, RiskLevel.WARNING, []), (135.0, RiskLevel.CRITICAL, ["electrical", "zone_gas"])]
    for t, level, sources in steps:
        clock.now = t
        fields = {
            "risk_level": level,
            "reason": "test",
            "risk_score": 50,
            "level_since": t,
            "machine_sources": sources,
            "features": MachineFeatures(),
            "isolation_state": IsolationState.ENERGIZED,
            "discharges_left": 2,
        }
        status = make(MachineStatus, src="test", sim_time=t, run_id=RUN, **fields)
        await bus.publish(topics.machine_status("B1", "SZ-07"), status)
    return [payload for _, payload in bus.messages(topics.TRACE_ALL)]


def _write_log(path: Path, traces: list[dict[str, Any]]) -> Path:
    lines = [{"wall": "", "topic": topics.block_status("B1"), "payload": _p(1, system_state="OBSERVATION")}]
    lines += [{"wall": "", "topic": topics.trace(str(p["src"])), "payload": p} for p in traces]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return path


async def test_replay_of_recorded_zone_decisions_agrees(tmp_path: Path) -> None:
    traces = await _zone_traces()
    assert len(traces) == 2
    rows = await replay([_write_log(tmp_path / "run.jsonl", traces)], "zone", DeterministicZoneDecider())
    assert [r.recorded for r in rows] == [
        "PREVENTION [derate(SZ-07 70%)]",
        "PREVENTION [isolate(SZ-07), suppress(SZ-07)]",
    ]
    assert agreement(rows) == 1.0


async def test_replay_reports_disagreements(tmp_path: Path) -> None:
    traces = await _zone_traces()
    tampered = json.loads(json.dumps(traces[0]))
    tampered["proposal"]["next_state"] = "OBSERVATION"
    log = _write_log(tmp_path / "run.jsonl", [*traces, tampered])
    rows = await replay([log], "zone", DeterministicZoneDecider())
    assert agreement(rows) == pytest.approx(2 / 3)
    text = summary_markdown(rows, "zone", "deterministic")
    assert "| OBSERVATION | 0 | 1 |" in text  # recorded OBSERVATION, replayed PREVENTION
    assert "## Disagreements" in text
    csv_path = write_replay(rows, tmp_path, "zone", "deterministic")
    assert csv_path.name == "replay_zone_deterministic.csv" and csv_path.with_suffix(".md").exists()


async def test_sampling_per_run_and_agent_after_scenario_filter(tmp_path):
    a, b = await _zone_traces()
    logs = []
    for run_id, scenario in [("A", "S0"), ("B", "S1"), ("C", "S2")]:
        traces = [
            dict(a, src="zone.B1", run_id=run_id),
            dict(a, src="zone.B2", run_id=run_id),
            dict(a, src="zone.B1", run_id=run_id),
            dict(b, src="zone.B1", run_id=run_id),
        ]
        log = _write_log(tmp_path / f"{run_id}.jsonl", traces)
        meta_path(log).write_text(json.dumps({"scenario_id": scenario, "run_id": run_id}))
        logs.append(log)
    sample = sampled_traces(logs, "zone", scenarios={"S1", "S2"}, changes_only=True, limit=4)
    assert [(t["run_id"], t["src"]) for t, _, _ in sample] == [
        ("B", "zone.B1"),
        ("B", "zone.B2"),
        ("B", "zone.B1"),
        ("C", "zone.B1"),
    ]


async def test_replay_counts_errors_separately_from_disagreements(tmp_path):
    class BrokenDecider:
        async def decide(self, ctx, view):
            raise DecisionError("invalid answer")

    log = _write_log(tmp_path / "run.jsonl", await _zone_traces())
    rows = await replay([log], "zone", BrokenDecider(), limit=1)
    assert len(rows) == 1 and rows[0].error == "invalid answer" and not rows[0].agree
    assert "Valid proposals: 0/1" in summary_markdown(rows, "zone", "langgraph")
