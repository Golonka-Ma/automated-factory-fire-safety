"""`python -m firesafety.bench` — run scenarios and check run logs (PLAN §9).


run    --scenarios S1[,S2...] --seeds 1[-N] --engine deterministic|langgraph --speed X [--agents none]
check  RUNS_DIR/<run_id>.jsonl [--scenario S1]
"""

import argparse
import json
import sys
from pathlib import Path

from firesafety.bench.expected import check, passed, read_log
from firesafety.bench.runner import format_result, meta_path, parse_seeds, run_one
from firesafety.common.config import Settings
from firesafety.common.enums import DecisionEngine
from firesafety.sim.scenario import load_scenario_by_id


def _cmd_run(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    scenarios = [s.strip() for s in args.scenarios.split(",") if s.strip()]
    seeds = parse_seeds(args.seeds)
    results = []
    for scenario_id in scenarios:
        for seed in seeds:
            print(f"--- {scenario_id} seed {seed} ({args.engine}, speed {args.speed})", flush=True)
            result = run_one(scenario_id, seed, args.engine, args.speed, args.agents != "none", settings)
            print(format_result(result), flush=True)
            results.append(result)
    passed_count = sum(r.passed for r in results)
    print(f"=== {passed_count}/{len(results)} runs passed")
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m firesafety.bench",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run scenarios and check them")
    run.add_argument("--scenarios", required=True, help="comma-separated scenario ids, e.g. S1,S3")
    run.add_argument("--seeds", default="1", help="e.g. 1, 1-10 or 1,4,7")
    engines = [e.value for e in DecisionEngine]
    run.add_argument("--engine", default=DecisionEngine.DETERMINISTIC.value, choices=engines)
    run.add_argument("--speed", type=float, default=10.0)
    run.add_argument("--agents", choices=["all", "none"], default="all", help="none = without runtime")
    run.set_defaults(func=_cmd_run)

    chk = sub.add_parser("check", help="check a run log against its scenario")
    chk.add_argument("log", help="path to RUNS_DIR/<run_id>.jsonl")
    chk.add_argument("--scenario", help="scenario id (default: from <run_id>.meta.json)")
    chk.set_defaults(func=_cmd_check)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
