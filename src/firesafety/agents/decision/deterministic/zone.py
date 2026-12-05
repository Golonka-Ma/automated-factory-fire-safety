"""Deterministic zone decider (PLAN §5.4.3): the zone state machine, a pure function of the context."""

from firesafety.agents.decision.contracts import DecisionResult, ZoneCommand, ZoneContext, ZoneProposal
from firesafety.agents.memory import MemoryView
from firesafety.common.enums import HvacMode, IsolationState, RiskLevel, SystemState, at_least

MIN_CONFIRMATION_SOURCES = 2


def decide_zone(ctx: ZoneContext) -> ZoneProposal:
    state = ctx.system_state
    commands: list[ZoneCommand] = []
    reasons: list[str] = []
    entered_now = False

    if state == SystemState.OBSERVATION:
        if not at_least(ctx.zone_risk, RiskLevel.WARNING):
            return ZoneProposal(next_state=state, reason=f"zone risk {ctx.zone_risk}: keep observing")
        state = SystemState.PREVENTION
        entered_now = True
        reasons.append(f"zone risk {ctx.zone_risk}: prevention")

    if state == SystemState.PREVENTION:
        for machine_id in sorted(ctx.machines):
            m = ctx.machines[machine_id]
            if (
                m.risk_level == RiskLevel.WARNING
                and m.isolation_state == IsolationState.ENERGIZED
                and not ctx.issued("derate", machine_id)
            ):
                percent = ctx.zone_rules.derate_percent
                commands.append(ZoneCommand(action="derate", machine_id=machine_id, percent=percent))
                reasons.append(f"derate {machine_id} (WARNING)")
            if (
                m.risk_level == RiskLevel.CRITICAL
                and m.isolation_state != IsolationState.ISOLATED
                and not ctx.issued("isolate", machine_id)
            ):
                commands.append(ZoneCommand(action="isolate", machine_id=machine_id))
                reasons.append(f"isolate {machine_id} (CRITICAL)")
            if (
                m.risk_level == RiskLevel.CRITICAL
                and len(m.confirmation) >= MIN_CONFIRMATION_SOURCES
                and m.discharges_left > 0
                and not ctx.issued("suppress", machine_id)
            ):
                commands.append(ZoneCommand(action="suppress", machine_id=machine_id))
                reasons.append(f"suppress {machine_id} (confirmed by {', '.join(m.confirmation)})")
        if (
            at_least(ctx.zone_risk, RiskLevel.WARNING)
            and at_least(ctx.zone_sensors.level, RiskLevel.NOTICE)
            and ctx.hvac_mode != HvacMode.CONTAINMENT
            and not ctx.issued("hvac_mode", None, HvacMode.CONTAINMENT)
        ):
            commands.append(ZoneCommand(action="hvac_mode", mode=HvacMode.CONTAINMENT))
            reasons.append("HVAC containment (smoke or gas in the zone)")
        if entered_now:
            return ZoneProposal(next_state=state, commands=commands, reason="; ".join(reasons))

        escalate_after = ctx.zone_rules.escalate_unresolved_critical_s
        unresolved = [
            machine_id
            for machine_id, m in ctx.machines.items()
            if m.risk_level == RiskLevel.CRITICAL
            and machine_id in ctx.timers.first_response_at
            and ctx.sim_time - ctx.timers.first_response_at[machine_id] >= escalate_after
        ]
        calm_since = ctx.timers.zone_risk_le_notice_since
        if unresolved:
            state = SystemState.ESCALATION
            reasons.append(f"escalation: {', '.join(sorted(unresolved))} still CRITICAL after the response")
        elif ctx.man_down_ids and at_least(ctx.zone_risk, RiskLevel.WARNING):
            state = SystemState.ESCALATION
            reasons.append(f"escalation: man down ({', '.join(ctx.man_down_ids)})")
        elif calm_since is not None and ctx.sim_time - calm_since >= ctx.zone_rules.return_to_observation_s:
            state = SystemState.OBSERVATION
            calm_for = ctx.sim_time - calm_since
            reasons.append(f"zone risk at most NOTICE for {calm_for:.0f} s: back to observation")
            if ctx.hvac_mode == HvacMode.CONTAINMENT:
                commands.append(ZoneCommand(action="hvac_mode", mode=HvacMode.NORMAL))

    if state == SystemState.ESCALATION and not reasons:
        reasons.append("escalated: the factory is in control")
    return ZoneProposal(next_state=state, commands=commands, reason="; ".join(reasons) or "no change")


class DeterministicZoneDecider:
    async def decide(self, ctx: ZoneContext, mem: MemoryView) -> DecisionResult[ZoneProposal]:
        return DecisionResult(decide_zone(ctx))
