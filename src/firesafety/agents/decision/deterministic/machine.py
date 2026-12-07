"""Deterministic machine decider (PLAN §5.3.2): risk level from thresholds, a pure function of the context."""

from firesafety.agents.decision.contracts import DecisionResult, MachineContext, MachineProposal
from firesafety.agents.memory import MemoryView
from firesafety.common.enums import DutyState, FireClass, MachineClass, RiskLevel
from firesafety.common.rules import exceedance_with

# (feature value, NOTICE threshold, WARNING threshold or None) per indicator group
Group = list[tuple[float | None, float, float | None]]


def _groups(ctx: MachineContext) -> dict[str, Group]:
    f, ind = ctx.features, ctx.indicators
    t_notice, t_warning = ctx.class_rules.t_max.notice, ctx.class_rules.t_max.warning
    dt_notice, dt_warning = ind.dT_dt.notice, ind.dT_dt.warning
    symmetric = f.phase_asymmetry is None or f.phase_asymmetry < ind.phase_asymmetry.notice
    if f.duty_state == DutyState.OVERLOAD and symmetric:
        t_notice += ctx.overload.t_max_offset
        t_warning = t_warning + ctx.overload.t_max_offset if t_warning is not None else None
        dt_notice *= ctx.overload.dT_dt_factor
        dt_warning = dt_warning * ctx.overload.dT_dt_factor if dt_warning is not None else None
    return {
        "thermal": [(f.t_max, t_notice, t_warning), (f.dT_dt_max, dt_notice, dt_warning)],
        "o3": [(f.o3, ind.o3.notice, ind.o3.warning)],
        "co": [(f.co, ind.co.notice, ind.co.warning)],
        "h2": [(f.h2, ind.h2.notice, ind.h2.warning)],
        "smoke": [(f.smoke, ind.smoke.notice, ind.smoke.warning)],
        "leak": [(f.i_leak, ind.i_leak.notice, ind.i_leak.warning)],
        "asymmetry": [(f.phase_asymmetry, ind.phase_asymmetry.notice, ind.phase_asymmetry.warning)],
    }


def _at_or_above(value: float | None, threshold: float | None) -> bool:
    return value is not None and threshold is not None and value >= threshold


def fire_class_hint(ctx: MachineContext) -> FireClass | None:
    f, ind = ctx.features, ctx.indicators
    if ctx.machine_class == MachineClass.BATTERY_RACK and _at_or_above(f.h2, ind.h2.notice):
        return FireClass.LI_ION
    if f.arc_flag or _at_or_above(f.i_leak, ind.i_leak.notice) or _at_or_above(f.o3, ind.o3.notice):
        return FireClass.ELECTRICAL
    if _at_or_above(f.smoke, ind.smoke.notice) or _at_or_above(f.co, ind.co.notice):
        return FireClass.A
    return None


def decide_machine(ctx: MachineContext) -> MachineProposal:
    f = ctx.features
    groups = _groups(ctx)
    notice = [name for name, items in groups.items() if any(_at_or_above(v, n) for v, n, _ in items)]
    warning = [name for name, items in groups.items() if any(_at_or_above(v, w) for v, _, w in items)]
    critical: list[str] = []
    if f.arc_flag:
        critical.append("arc")
    if f.h2 is not None and f.h2 > ctx.critical.h2:
        critical.append("h2")
    if f.t_max_confirmed is not None and f.t_max_confirmed > ctx.critical.t_max_confirmed:
        critical.append("thermal")

    if critical:
        level = RiskLevel.CRITICAL
        reason = f"CRITICAL: {', '.join(critical)}"
    elif len(warning) >= 2:
        level = RiskLevel.WARNING
        reason = f"WARNING: {', '.join(warning)} above WARNING"
        e_now = exceedance_with(f, ctx.class_rules, ctx.indicators, ctx.critical)
        start = ctx.warning_episode_start
        if (
            start is not None
            and ctx.sim_time - start >= ctx.critical.warning_no_improvement_s
            and e_now >= ctx.critical.improvement_ratio * ctx.warning_episode_e_max
        ):
            level = RiskLevel.CRITICAL
            critical = ["warning_no_improvement"]
            reason = f"CRITICAL: WARNING for {ctx.sim_time - start:.0f} s without improvement"
    elif notice or warning:
        level = RiskLevel.NOTICE
        reason = f"NOTICE: {', '.join(sorted(set(notice) | set(warning)))} above NOTICE"
    else:
        level = RiskLevel.NORMAL
        reason = "NORMAL: all indicators below NOTICE"

    return MachineProposal(
        risk_level=level,
        fire_class_hint=fire_class_hint(ctx),
        notice_groups=notice,
        warning_groups=warning,
        critical_reasons=critical,
        reason=reason,
    )


class DeterministicMachineDecider:
    async def decide(self, ctx: MachineContext, mem: MemoryView) -> DecisionResult[MachineProposal]:
        return DecisionResult(decide_machine(ctx))
