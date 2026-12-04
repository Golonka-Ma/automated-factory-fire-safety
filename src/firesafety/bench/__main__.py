"""`python -m firesafety.bench` — run scenarios, check run logs, replay decisions (PLAN §9).

run     --scenarios S1[,S2...] --seeds 1[-N] --engine deterministic|langgraph --speed X [--agents none]
        [--batch NAME]   (report in RESULTS_DIR/<batch>/: runs.txt, runs.csv, summary.md)
check   RUNS_DIR/<run_id>.jsonl [--scenario S1]
replay  --runs RESULTS_DIR/<batch> --agent machine|zone|factory|fire_support --engine deterministic|langgraph
"""

import argparse
import json
import sys
from pathlib import Path

from firesafety.bench.expected import check, meta_path, passed, read_log
from firesafety.bench.metrics import AGENT_TYPES
from firesafety.bench.replay import agreement, run_replay, write_replay
from firesafety.bench.runner import (
    BrokerBusyError,
    RunResult,
    batch_runs,
    default_batch_name,
    format_result,
    parse_seeds,
    run_batch,
)
from firesafety.common.config import Settings
from firesafety.common.enums import DecisionEngine
from firesafety.runtime.registry import deciders
from firesafety.sim.scenario import load_scenario_by_id


def _cmd_run(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    scenarios = [s.strip() for s in args.scenarios.split(",") if s.strip()]
    batch = args.batch or default_batch_name()

    def show(result: RunResult) -> None:
        print(format_result(result), flush=True)

    print(f"=== batch {batch}: {', '.join(scenarios)} seeds {args.seeds} ({args.engine}, speed {args.speed})")
    try:
        results = run_batch(
            scenarios,
            parse_seeds(args.seeds),
            args.engine,
            args.speed,
            args.agents != "none",
            settings,
            batch,
            on_result=show,
        )
    except BrokerBusyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    passed_count = sum(r.passed for r in results)
    print(f"=== {passed_count}/{len(results)} runs passed; report: {settings.results_dir / batch}")
    return 0 if passed_count == len(results) else 1


def _cmd_check(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    log_path = Path(args.log)
    meta_file = meta_path(log_path)
    meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}
    scenario_id = args.scenario or meta.get("scenario_id")
    if not scenario_id:
        print("cannot tell the scenario: pass --scenario", file=sys.stderr)
        return 2
    scenario = load_scenario_by_id(scenario_id, settings.scenarios_dir)
    run_id = meta.get("run_id") or log_path.name.removesuffix(".jsonl")
    results = check(scenario, read_log(log_path), run_id)
    for result in results:
        print(result.format())
    ok = passed(results)
    print("=== PASS" if ok else "=== FAIL")
    return 0 if ok else 1


def _cmd_replay(args: argparse.Namespace) -> int:
    batch_dir = Path(args.runs)
    logs = [path for path in batch_runs(batch_dir) if path.exists()]
    if not logs:
        print(f"no run logs listed in {batch_dir / 'runs.txt'}", file=sys.stderr)
        return 2
    decider = getattr(deciders(DecisionEngine(args.engine)), args.agent)
    rows = run_replay(logs, args.agent, decider)
    csv_path = write_replay(rows, batch_dir, args.agent, args.engine)
    print(csv_path.with_suffix(".md").read_text(encoding="utf-8"))
    share = agreement(rows)
    return 0 if share == 1.0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m firesafety.bench",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)
    engines = [e.value for e in DecisionEngine]

    run = sub.add_parser("run", help="run scenarios, check them and write the batch report")
    run.add_argument("--scenarios", required=True, help="comma-separated scenario ids, e.g. S1,S3")
    run.add_argument("--seeds", default="1", help="e.g. 1, 1-10 or 1,4,7")
    run.add_argument("--engine", default=DecisionEngine.DETERMINISTIC.value, choices=engines)
    run.add_argument("--speed", type=float, default=10.0)
    run.add_argument("--agents", choices=["all", "none"], default="all", help="none = without runtime")
    run.add_argument("--batch", help="batch name (default: current UTC time); runs are added to the batch")
    run.set_defaults(func=_cmd_run)

    chk = sub.add_parser("check", help="check a run log against its scenario")
    chk.add_argument("log", help="path to RUNS_DIR/<run_id>.jsonl")
    chk.add_argument("--scenario", help="scenario id (default: from <run_id>.meta.json)")
    chk.set_defaults(func=_cmd_check)

    rep = sub.add_parser("replay", help="replay recorded decisions of a batch through a decider")
    rep.add_argument("--runs", required=True, help="batch directory RESULTS_DIR/<batch>")
    rep.add_argument("--agent", required=True, choices=AGENT_TYPES)
    rep.add_argument("--engine", default=DecisionEngine.DETERMINISTIC.value, choices=engines)
    rep.set_defaults(func=_cmd_replay)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
