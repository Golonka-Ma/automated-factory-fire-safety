"""Deterministic fire-support decider (PLAN §5.8): fills the fixed brief template from the context."""

from firesafety.agents.decision.contracts import DecisionResult, FireSupportContext, FireSupportProposal
from firesafety.agents.memory import MemoryView


def _items(values: list[str]) -> str:
    return ", ".join(values) if values else "none"


def brief_text(ctx: FireSupportContext) -> str:
    origin = ctx.origin
    detected = f"{ctx.detected_at:.0f}" if ctx.detected_at is not None else "unknown"
    summary = [
        f"{s.machine} {s.agent} {s.discharges_used} used, {s.discharges_left} left"
        for s in ctx.suppression_summary
    ]
    return (
        f"Fire origin: {origin.machine or 'unknown machine'} in {origin.block} "
        f"({origin.fire_class or 'unknown class'}), detected at t={detected}s. "
        f"Affected blocks: {_items(ctx.affected_blocks)}. "
        f"Suppression: {_items(summary)}. "
        f"Persons unaccounted: {ctx.missing_persons_count}. "
        f"Energized: {_items(ctx.energized_circuits)}. "
        f"Hazmat: {_items(ctx.hazmat_inventory)}."
    )


class DeterministicFireSupportDecider:
    async def decide(self, ctx: FireSupportContext, mem: MemoryView) -> DecisionResult[FireSupportProposal]:
        return DecisionResult(FireSupportProposal(origin_and_spread=brief_text(ctx)))
