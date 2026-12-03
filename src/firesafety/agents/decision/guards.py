"""Shared hard invariants checked by the shells for both engines (PLAN §5.9).

A rejected item is dropped and reported in `trace.guard_rejections`. The deterministic deciders never
trigger a guard (asserted by tests).
"""

from dataclasses import dataclass, field

from firesafety.agents.decision.contracts import (
    A4Proposal,
    FactoryCommand,
    FactoryContext,
    FactoryProposal,
    ZoneCommand,
    ZoneContext,
    ZoneProposal,
)
from firesafety.common.config import GuardRules
from firesafety.common.enums import SuppressionAuthority, SystemState, UtilityState

MIN_CONFIRMATION_SOURCES = 2


ALLOWED_ZONE_TRANSITIONS = {
    (SystemState.OBSERVATION, SystemState.PREVENTION),
    (SystemState.PREVENTION, SystemState.OBSERVATION),
    (SystemState.PREVENTION, SystemState.ESCALATION),
}


@dataclass
class GuardOutcome:
    next_state: SystemState
    commands: list[ZoneCommand] = field(default_factory=list)
    rejections: list[str] = field(default_factory=list)


def _duplicate(ctx: ZoneContext, cmd: ZoneCommand) -> bool:
    """G2: same command pending or DONE in the incident (a derate to the same or a higher percent counts)."""
    for action in ctx.actions:
        if action.result not in ("pending", "DONE") or action.action != cmd.action:
            continue
        if action.machine_id != cmd.machine_id:
            continue
        if cmd.action == "derate":
            if action.percent is not None and cmd.percent is not None and action.percent <= cmd.percent:
                return True
        elif cmd.action == "hvac_mode":
            if action.mode == cmd.mode:
                return True
        else:
            return True
    return False


def check_zone_proposal(ctx: ZoneContext, proposal: ZoneProposal, guards: GuardRules) -> GuardOutcome:
    """Apply G1–G6 to a zone proposal."""
    current = ctx.system_state
    outcome = GuardOutcome(next_state=proposal.next_state)

    # G3: allowed transitions (ESCALATION -> OBSERVATION only through the operator reset in the shell)
    if proposal.next_state != current and (current, proposal.next_state) not in ALLOWED_ZONE_TRANSITIONS:
        outcome.rejections.append(f"G3: transition {current} -> {proposal.next_state} is not allowed")
        outcome.next_state = current

    accepted: list[ZoneCommand] = []
    for cmd in proposal.commands:
        label = f"{cmd.action}({cmd.machine_id or ctx.block_id})"
        # G1: authority - machine commands only for machines of this block; parameters complete
        if cmd.action in ("derate", "isolate", "suppress") and cmd.machine_id not in ctx.machines:
            outcome.rejections.append(f"G1: {label}: machine is not in block {ctx.block_id}")
            continue
        if cmd.action == "derate" and cmd.percent is None:
            outcome.rejections.append(f"G1: {label}: derate needs a percent")
            continue
        if cmd.action == "hvac_mode" and cmd.mode is None:
            outcome.rejections.append(f"G1: {label}: hvac_mode needs a mode")
            continue
        # G6: no suppression from an escalated zone (the factory has priority)
        if cmd.action == "suppress" and current == SystemState.ESCALATION:
            outcome.rejections.append(f"G6: {label}: zone is in ESCALATION")
            continue
        # G5 (optional): suppression only with at least 2 confirmation sources
        if cmd.action == "suppress" and guards.suppress_requires_confirmation:
            machine = ctx.machines[cmd.machine_id or ""]
            if len(machine.confirmation) < MIN_CONFIRMATION_SOURCES:
                outcome.rejections.append(f"G5: {label}: fewer than 2 confirmation sources")
                continue
        # G2: idempotency
        if _duplicate(ctx, cmd) or any(_same(cmd, other) for other in accepted):
            outcome.rejections.append(f"G2: {label}: already issued in this incident")
            continue
        accepted.append(cmd)
    outcome.commands = accepted
    return outcome


def _same(a: ZoneCommand, b: ZoneCommand) -> bool:
    return a.action == b.action and a.machine_id == b.machine_id and a.mode == b.mode


@dataclass
class FactoryGuardOutcome:
    evacuate_blocks: list[str] = field(default_factory=list)
    cutoff_blocks: list[str] = field(default_factory=list)
    take_suppression_authority: list[str] = field(default_factory=list)
    commands: list[FactoryCommand] = field(default_factory=list)
    a4_request: A4Proposal | None = None
    rejections: list[str] = field(default_factory=list)


def check_factory_proposal(
    ctx: FactoryContext, proposal: FactoryProposal, machines: dict[str, list[str]]
) -> FactoryGuardOutcome:
    """Apply G1, G2 and G7 to a factory proposal. `machines` lists the machine ids of every block.


    Evacuating an evacuated block or taking an authority already held are no-ops and are dropped silently.
    """
    outcome = FactoryGuardOutcome()

    def escalated(block: str) -> bool:
        return ctx.blocks[block].system_state == SystemState.ESCALATION

    for block in dict.fromkeys(proposal.evacuate_blocks):
        if block not in ctx.blocks:
            outcome.rejections.append(f"G1: evacuate({block}): unknown block")
        elif not escalated(block):
            outcome.rejections.append(f"G7: evacuate({block}): block is not in ESCALATION (A4 only)")
        elif block not in ctx.evacuate_blocks:
            outcome.evacuate_blocks.append(block)
    for block in dict.fromkeys(proposal.cutoff_blocks):
        if block not in ctx.blocks:
            outcome.rejections.append(f"G1: cutoff({block}): unknown block")
        elif not escalated(block):
            outcome.rejections.append(f"G7: cutoff({block}): block is not in ESCALATION (A4 only)")
        elif ctx.blocks[block].cutoff_issued or ctx.utilities.get(block) == UtilityState.CUTOFF:
            outcome.rejections.append(f"G2: cutoff({block}): already issued in this incident")
        else:
            outcome.cutoff_blocks.append(block)
    for block in dict.fromkeys(proposal.take_suppression_authority):
        if block not in ctx.blocks:
            outcome.rejections.append(f"G1: take_authority({block}): unknown block")
        elif ctx.suppression_authority.get(block) != SuppressionAuthority.FACTORY:
            outcome.take_suppression_authority.append(block)
    for cmd in proposal.commands:
        label = f"suppress({cmd.block_id}.{cmd.machine_id})"
        if cmd.machine_id not in machines.get(cmd.block_id, []):
            outcome.rejections.append(f"G1: {label}: unknown machine")
        elif ctx.blocks[cmd.block_id].factory_suppress_issued or any(
            other.block_id == cmd.block_id for other in outcome.commands
        ):
            outcome.rejections.append(f"G2: {label}: factory suppression already issued for the block")
        else:
            outcome.commands.append(cmd)
    if proposal.a4_request is not None:
        if ctx.a4_request is not None:
            outcome.rejections.append("G2: a4_request: an A4 request already exists in this incident")
        else:
            outcome.a4_request = proposal.a4_request
    return outcome
