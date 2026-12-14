"""`python -m firesafety.bench` — run scenarios, check run logs, replay decisions (PLAN §9).

run     --scenarios S1[,S2...] --seeds 1[-N] --engine deterministic|langgraph --speed X [--agents none]
        [--batch NAME]   (report in RESULTS_DIR/<batch>/: runs.txt, runs.csv, summary.md)
check   RUNS_DIR/<run_id>.jsonl [--scenario S1]
replay  --runs RESULTS_DIR/<batch> --agent machine|zone|factory|fire_support --engine deterministic|langgraph
"""

import argparse
import json
import sys
import tempfile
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
from firesafety.common.config import Settings, load_config, load_llm_config
from firesafety.common.enums import DecisionEngine
from firesafety.runtime.registry import deciders
from firesafety.sim.scenario import load_scenario_by_id


def _cmd_run(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    if args.engine == DecisionEngine.LANGGRAPH.value and args.agents != "none":
        model = load_llm_config(settings.config_dir).model
        print(f"LangGraph engine (interim, D39): zone agents use {model}; other agents are deterministic.")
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
    logs = batch_runs(batch_dir)
    engine = DecisionEngine(args.engine)
    sampled = bool(args.scenarios or args.changes_only or args.limit is not None)
    if engine == DecisionEngine.DETERMINISTIC and not sampled:
        logs = [path for path in logs if path.is_file()]
    if not logs:
        print(f"no run logs listed in {batch_dir / 'runs.txt'}", file=sys.stderr)
        return 2
    if any(not path.is_file() for path in logs):
        print("A log listed in runs.txt is missing. Restore the JSONL or correct its path.", file=sys.stderr)
        return 2
    scenarios = {s.strip() for s in args.scenarios.split(",") if s.strip()} if args.scenarios else None
    metadata = {}
    if engine == DecisionEngine.LANGGRAPH:
        if args.agent != "zone":
            print("This Stage 2 checkpoint supports LangGraph replay for --agent zone.", file=sys.stderr)
            return 2
        try:
            from firesafety.agents.decision.llm.deciders import LangGraphZoneDecider
        except ModuleNotFoundError as exc:
            if (exc.name or "").split(".")[0] not in {"langgraph", "langchain_core", "langchain_ollama"}:
                raise
            print("Install the Stage 2 dependencies with 'uv sync --extra llm'.", file=sys.stderr)
            return 2
        config_dir = Settings.from_env().config_dir
        cfg = load_llm_config(config_dir).model_copy(update={"tools": False})
        decider = LangGraphZoneDecider(load_config(config_dir), cfg)
        metadata = {
            "engine": args.engine,
            "agent": args.agent,
            "model": cfg.model,
            "prompt_hash": decider.prompt_hash,
            "config": cfg.model_dump(),
            "scenarios": sorted(scenarios or []),
            "changes_only": args.changes_only,
            "limit": args.limit,
        }
    else:
        decider = getattr(deciders(engine), args.agent)

    def show_progress(done: int, total: int | None, mean_ms: float) -> None:
        print(f"Replay {done}/{total or '?'}  mean {mean_ms:.0f} ms", flush=True)

    try:
        rows = run_replay(
            logs,
            args.agent,
            decider,
            scenarios=scenarios,
            changes_only=args.changes_only,
            limit=args.limit,
            on_progress=show_progress if metadata else None,
        )
    except (OSError, ValueError, KeyError) as exc:
        print(f"Cannot replay batch: {exc}", file=sys.stderr)
        return 2
    if not rows and (metadata or sampled):
        print("No matching decision traces.", file=sys.stderr)
        return 2
    output = batch_dir
    if metadata or sampled:
        output = Path(tempfile.mkdtemp(prefix=f"replay-{args.engine}-{args.agent}-", dir=batch_dir))
    if metadata:
        metadata["decisions"] = len(rows)
        (output / "replay.meta.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    csv_path = write_replay(rows, output, args.agent, args.engine)
    if output != batch_dir:
        print(f"CSV: {csv_path}")
    print(csv_path.with_suffix(".md").read_text(encoding="utf-8"))
    if engine == DecisionEngine.LANGGRAPH:
        return 0 if any(row.error is None for row in rows) else 1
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
    rep.add_argument("--scenarios", help="filter by comma-separated scenario IDs from run metadata")
    rep.add_argument("--changes-only", action="store_true", help="first trace and changes per agent/run")
    rep.add_argument("--limit", type=int, help="maximum number of decisions after filtering")
    rep.set_defaults(func=_cmd_replay)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
