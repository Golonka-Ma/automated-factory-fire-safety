"""Batch report (PLAN §9.2, §9.4): `results/<batch>/runs.csv` and `results/<batch>/summary.md`.

Aggregates are computed per scenario x engine x model. False actions per hour are reported for scenarios
without `must` items (the baseline S0), where every command is a false action.
"""

import csv
import statistics
from dataclasses import dataclass, field
from pathlib import Path

from firesafety.bench.metrics import AGENT_TYPES, RunMetrics, percentile

SECONDS_PER_HOUR = 3600.0


@dataclass
class GroupSummary:
    scenario_id: str
    engine: str
    model: str
    runs: int = 0
    passed: int = 0
    must_hit: int = 0
    must_total: int = 0
    commands: int = 0
    duration_s: float = 0.0
    baseline: bool = True  # no `must` items in the scenario
    guard_rejections: int = 0
    low_confirmation_suppressions: int = 0
    decision_errors: int = 0
    delays: dict[str, list[float]] = field(default_factory=dict)
    wall_ms: dict[str, list[float]] = field(default_factory=dict)
    sim_latency_s: dict[str, list[float]] = field(default_factory=dict)
    suite: str = "baseline"  # scenario suite (PLAN §6.3)
    early: int = 0
    late: int = 0
    missed: int = 0

    @property
    def false_actions_per_hour(self) -> float | None:
        if not self.baseline or self.duration_s <= 0:
            return None
        return self.commands / (self.duration_s / SECONDS_PER_HOUR)


def aggregate(runs: list[RunMetrics]) -> list[GroupSummary]:
    """One summary per (scenario, engine, model), sorted by these keys."""
    groups: dict[tuple[str, str, str], GroupSummary] = {}
    for run in runs:
        key = (run.scenario_id, run.engine, run.model)
        g = groups.setdefault(key, GroupSummary(*key))
        g.runs += 1
        g.passed += run.passed
        g.suite = run.suite
        g.must_hit += run.must_hit
        g.must_total += run.must_total
        g.early += len(run.early)
        g.late += len(run.late)
        g.missed += len(run.missed)
        g.commands += run.commands_total
        g.duration_s += run.duration_s
        g.baseline = g.baseline and run.must_total == 0
        g.guard_rejections += run.guard_rejections
        g.low_confirmation_suppressions += run.low_confirmation_suppressions
        g.decision_errors += run.decision_errors
        for label, delay in run.delays.items():
            values = g.delays.setdefault(label, [])
            if delay is not None:
                values.append(delay)
        for kind in AGENT_TYPES:
            g.wall_ms.setdefault(kind, []).extend(run.wall_ms.get(kind, []))
            g.sim_latency_s.setdefault(kind, []).extend(run.sim_latency_s.get(kind, []))
    return [groups[key] for key in sorted(groups)]


def write_runs_csv(runs: list[RunMetrics], path: Path) -> None:
    rows = [run.row() for run in runs]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        if not rows:
            return
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _share(part: int, total: int) -> str:
    return f"{100.0 * part / total:.0f} % ({part}/{total})" if total else "-"


def _num(value: float | None, digits: int = 1) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def _mean_std(values: list[float]) -> tuple[float | None, float | None]:
    if not values:
        return None, None
    return statistics.fmean(values), statistics.stdev(values) if len(values) > 1 else 0.0


def summary_markdown(groups: list[GroupSummary], batch: str) -> str:
    lines = [
        f"# Batch `{batch}`",
        "",
        "## Results",
        "",
        "Unsatisfied `must` items: Early = first occurrence before the window, Late = after it, "
        "Missed = none.",
        "",
        "| Scenario | Suite | Engine | Model | Runs | Passed | Must satisfied | Early | Late | Missed "
        "| Guard rejections | Suppressions < 2 sources | Decision errors | False actions / h |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for g in groups:
        lines.append(
            f"| {g.scenario_id} | {g.suite} | {g.engine} | {g.model} | {g.runs} "
            f"| {_share(g.passed, g.runs)} | {_share(g.must_hit, g.must_total)} "
            f"| {g.early} | {g.late} | {g.missed} | {g.guard_rejections} "
            f"| {g.low_confirmation_suppressions} | {g.decision_errors} "
            f"| {_num(g.false_actions_per_hour, 2)} |"
        )
    lines += [
        "",
        "## Delays of `must` items",
        "",
        "Delay = time of the first occurrence - start of the item's window [s].",
        "",
        "| Scenario | Engine | Model | Item | Occurred | Mean [s] | Std [s] |",
        "|---|---|---|---|---|---|---|",
    ]
    for g in groups:
        for label, values in g.delays.items():
            mean, std = _mean_std(values)
            lines.append(
                f"| {g.scenario_id} | {g.engine} | {g.model} | {label} | {len(values)}/{g.runs} "
                f"| {_num(mean)} | {_num(std)} |"
            )
    lines += [
        "",
        "## Decision latency",
        "",
        "Traced decisions only (on change, on guard rejections or errors, otherwise every `trace_period_s`).",
        "",
        "| Scenario | Engine | Model | Agent | Decisions | Wall p50 [ms] | Wall p95 [ms] "
        "| Sim latency mean [s] |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for g in groups:
        for kind in AGENT_TYPES:
            wall, sim = g.wall_ms.get(kind, []), g.sim_latency_s.get(kind, [])
            if not wall:
                continue
            sim_mean = statistics.fmean(sim) if sim else None
            lines.append(
                f"| {g.scenario_id} | {g.engine} | {g.model} | {kind} | {len(wall)} "
                f"| {_num(percentile(wall, 50), 2)} | {_num(percentile(wall, 95), 2)} | {_num(sim_mean, 2)} |"
            )
    return "\n".join(lines) + "\n"


def write_report(runs: list[RunMetrics], out_dir: Path, batch: str) -> None:
    """Write `runs.csv` and `summary.md` of a batch into `out_dir`."""
    write_runs_csv(runs, out_dir / "runs.csv")
    (out_dir / "summary.md").write_text(summary_markdown(aggregate(runs), batch), encoding="utf-8")
