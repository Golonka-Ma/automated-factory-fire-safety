"""Open-loop replay (PLAN §9.3): recorded decision contexts are fed to a decider without the simulator.

Every trace of the selected agent type is replayed; the new proposal is compared with the recorded one:
machine `risk_level`, zone `next_state` and commands, factory actions, fire-support text. The agent memory
is not recorded, so deciders get an empty `MemoryView`.
"""

import asyncio
import csv
import json
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from firesafety.agents.decision.contracts import (
    DecisionError,
    FactoryContext,
    FactoryProposal,
    FireSupportContext,
    FireSupportProposal,
    MachineContext,
    MachineProposal,
    ZoneCommand,
    ZoneContext,
    ZoneProposal,
)
from firesafety.agents.memory import AgentMemory
from firesafety.bench.metrics import agent_type

MODELS: dict[str, tuple[type[BaseModel], type[BaseModel]]] = {
    "machine": (MachineContext, MachineProposal),
    "zone": (ZoneContext, ZoneProposal),
    "factory": (FactoryContext, FactoryProposal),
    "fire_support": (FireSupportContext, FireSupportProposal),
}


@dataclass
class ReplayRow:
    run_id: str
    agent_id: str
    sim_time: float
    recorded: str
    replayed: str
    recorded_level: str | None
    replayed_level: str | None

    @property
    def agree(self) -> bool:
        return self.recorded == self.replayed


def _zone_command(command: ZoneCommand) -> str:
    args = [command.machine_id or ""]
    if command.percent is not None:
        args.append(f"{command.percent}%")
    if command.mode is not None:
        args.append(command.mode.value)
    return f"{command.action}({' '.join(a for a in args if a)})"


def decision_key(agent: str, proposal: Any) -> str:
    """The compared part of a proposal, as text."""
    if isinstance(proposal, MachineProposal):
        return proposal.risk_level.value
    if isinstance(proposal, ZoneProposal):
        commands = sorted(_zone_command(c) for c in proposal.commands)
        return f"{proposal.next_state.value} [{', '.join(commands)}]"
    if isinstance(proposal, FactoryProposal):
        parts = {
            "evacuate": sorted(proposal.evacuate_blocks),
            "cutoff": sorted(proposal.cutoff_blocks),
            "authority": sorted(proposal.take_suppression_authority),
            "suppress": sorted(f"{c.block_id}.{c.machine_id}" for c in proposal.commands),
            "a4": proposal.a4_request is not None,
        }
        return json.dumps(parts, sort_keys=True)
    if isinstance(proposal, FireSupportProposal):
        return proposal.origin_and_spread
    raise TypeError(f"unknown proposal for {agent}: {type(proposal).__name__}")


def level_of(proposal: Any) -> str | None:
    """Level or state used in the confusion matrix (machine and zone only)."""
    if isinstance(proposal, MachineProposal):
        return proposal.risk_level.value
    if isinstance(proposal, ZoneProposal):
        return proposal.next_state.value
    return None


def read_traces(log_path: Path, agent: str) -> list[dict[str, Any]]:
    """Trace payloads of the agent type from a run log (other lines are skipped without parsing)."""
    traces: list[dict[str, Any]] = []
    with log_path.open(encoding="utf-8") as fh:
        for line in fh:
            if '"trace/' not in line:
                continue
            try:
                record = json.loads(line)
                topic, payload = str(record["topic"]), record["payload"]
            except (ValueError, KeyError, TypeError):
                continue
            if not topic.startswith("trace/") or payload.get("proposal") is None:
                continue
            if agent_type(str(payload.get("src", ""))) == agent:
                traces.append(payload)
    return traces


async def replay(log_paths: Iterable[Path], agent: str, decider: Any) -> list[ReplayRow]:
    context_model, proposal_model = MODELS[agent]
    view = AgentMemory(0.0).view()
    rows: list[ReplayRow] = []
    for log_path in log_paths:
        for trace in read_traces(log_path, agent):
            recorded = proposal_model.model_validate(trace["proposal"])
            ctx = context_model.model_validate(trace["context"])
            try:
                replayed: Any = (await decider.decide(ctx, view)).proposal
                replayed_key, replayed_level = decision_key(agent, replayed), level_of(replayed)
            except DecisionError as exc:
                replayed_key, replayed_level = f"error: {exc}", None
            rows.append(
                ReplayRow(
                    run_id=str(trace.get("run_id", "")),
                    agent_id=str(trace.get("src", "")),
                    sim_time=float(trace.get("sim_time_triggered", 0.0)),
                    recorded=decision_key(agent, recorded),
                    replayed=replayed_key,
                    recorded_level=level_of(recorded),
                    replayed_level=replayed_level,
                )
            )
    return rows


def run_replay(log_paths: Iterable[Path], agent: str, decider: Any) -> list[ReplayRow]:
    return asyncio.run(replay(log_paths, agent, decider))


def agreement(rows: list[ReplayRow]) -> float | None:
    return sum(r.agree for r in rows) / len(rows) if rows else None


def summary_markdown(rows: list[ReplayRow], agent: str, engine: str, max_disagreements: int = 20) -> str:
    share = agreement(rows)
    lines = [
        f"# Replay: {agent} agent, {engine} decider",
        "",
        f"Decisions: {len(rows)}; agreement: {'-' if share is None else f'{100.0 * share:.1f} %'}",
    ]
    pairs = Counter((r.recorded_level, r.replayed_level) for r in rows if r.recorded_level is not None)
    if pairs:
        levels = sorted({level for pair in pairs for level in pair if level is not None})
        lines += [
            "",
            "## Confusion matrix (rows: recorded, columns: replayed)",
            "",
            "| | " + " | ".join(levels) + " |",
            "|---|" + "---|" * len(levels),
        ]
        for recorded in levels:
            counts = [str(pairs.get((recorded, replayed), 0)) for replayed in levels]
            lines.append(f"| {recorded} | " + " | ".join(counts) + " |")
    disagreements = [r for r in rows if not r.agree]
    if disagreements:
        lines += [
            "",
            "## Disagreements",
            "",
            "| Run | Agent | t [s] | Recorded | Replayed |",
            "|---|---|---|---|---|",
        ]
        for r in disagreements[:max_disagreements]:
            lines.append(f"| {r.run_id} | {r.agent_id} | {r.sim_time:.1f} | {r.recorded} | {r.replayed} |")
        if len(disagreements) > max_disagreements:
            lines.append(f"\n{len(disagreements) - max_disagreements} more in the CSV file.")
    return "\n".join(lines) + "\n"


def write_replay(rows: list[ReplayRow], batch_dir: Path, agent: str, engine: str) -> Path:
    """Write `replay_<agent>_<engine>.csv` and `.md` into the batch directory; returns the CSV path."""
    csv_path = batch_dir / f"replay_{agent}_{engine}.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["run_id", "agent_id", "sim_time", "agree", "recorded", "replayed"])
        for r in rows:
            writer.writerow([r.run_id, r.agent_id, r.sim_time, r.agree, r.recorded, r.replayed])
    csv_path.with_suffix(".md").write_text(summary_markdown(rows, agent, engine), encoding="utf-8")
    return csv_path
