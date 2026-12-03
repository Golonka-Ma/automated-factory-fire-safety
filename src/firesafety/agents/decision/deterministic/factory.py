"""Deterministic factory decider (PLAN §5.5.2): a pure function of the context."""

from firesafety.agents.decision.contracts import (
    A4Proposal,
    DecisionResult,
    FactoryCommand,
    FactoryContext,
    FactoryProposal,
)
from firesafety.agents.memory import MemoryView
from firesafety.common.enums import RiskLevel, SuppressionAuthority, SystemState, UtilityState, at_least


def a4_reasons(ctx: FactoryContext) -> list[str]:
    """Reasons for the A4 full-evacuation request (PLAN §5.5.2), empty if there are none."""
    rules = ctx.factory_rules
    now = ctx.sim_time
    escalated = sorted(b for b, blk in ctx.blocks.items() if blk.system_state == SystemState.ESCALATION)
    reasons: list[str] = []
    spread = sorted(
        b
        for b, blk in ctx.blocks.items()
        if at_least(blk.zone_risk, RiskLevel.WARNING) and any(e != b for e in escalated)
    )
    if escalated and spread:
        reasons.append(f"propagation: {', '.join(spread)} at WARNING or above")
    for b, blk in sorted(ctx.blocks.items()):
        since = blk.man_down_since
        if since is not None and b in ctx.evacuate_blocks and now - since >= rules.man_down_escalation_s:
            reasons.append(f"man down in {b} for {now - since:.0f} s")
    for b in escalated:
        blk = ctx.blocks[b]
        origin = blk.fire_origin
        if origin is None or origin.risk_level != RiskLevel.CRITICAL:
            continue
        ack_at = blk.factory_suppress_ack_at
        machine = f"{b}.{origin.machine_id}"
        if ack_at is not None and now - ack_at >= rules.ineffective_suppression_s:
            reasons.append(f"{machine} still CRITICAL {now - ack_at:.0f} s after factory suppression")
        elif blk.discharges_left_at_escalation == 0:
            reasons.append(f"{machine} still CRITICAL and no suppression agent left")
    return reasons


def decide_factory(ctx: FactoryContext) -> FactoryProposal:
    proposal = FactoryProposal(reason="")
    reasons: list[str] = []
    for b in sorted(ctx.blocks):
        blk = ctx.blocks[b]
        if blk.system_state != SystemState.ESCALATION:
            continue
        if blk.occupancy > 0 and b not in ctx.evacuate_blocks:
            proposal.evacuate_blocks.append(b)
            reasons.append(f"evacuate {b} ({blk.occupancy} persons)")
        if ctx.utilities.get(b) == UtilityState.ACTIVE and not blk.cutoff_issued:
            proposal.cutoff_blocks.append(b)
            reasons.append(f"cut off utilities of {b}")
        if ctx.suppression_authority.get(b) != SuppressionAuthority.FACTORY:
            proposal.take_suppression_authority.append(b)
        origin = blk.fire_origin
        if origin is not None and origin.discharges_left > 0 and not blk.factory_suppress_issued:
            proposal.commands.append(FactoryCommand(block_id=b, machine_id=origin.machine_id))
            reasons.append(f"suppress {b}.{origin.machine_id}")
    a4 = a4_reasons(ctx)
    if a4 and ctx.a4_request is None:
        proposal.a4_request = A4Proposal(reason="; ".join(a4))
        reasons.append(f"request A4 full evacuation ({'; '.join(a4)})")
    proposal.reason = "; ".join(reasons) or "escalation handled, nothing new"
    return proposal


class DeterministicFactoryDecider:
    async def decide(self, ctx: FactoryContext, mem: MemoryView) -> DecisionResult[FactoryProposal]:
        return DecisionResult(decide_factory(ctx))
