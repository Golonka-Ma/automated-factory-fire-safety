"""Zone contexts shared by deterministic and LangGraph tests."""

from pathlib import Path

from firesafety.agents.decision.contracts import (
    MachineSummary,
    ZoneActionInfo,
    ZoneContext,
    ZoneSensorSummary,
    ZoneTimers,
)
from firesafety.common.config import load_config
from firesafety.common.enums import (
    HvacMode,
    IsolationState,
    RiskLevel,
    SuppressionAuthority,
    SuppressionState,
    SystemState,
    max_level,
)

RULES = load_config(Path(__file__).resolve().parents[2] / "config").rules


def ms(
    level: RiskLevel = RiskLevel.NORMAL,
    isolation: IsolationState = IsolationState.ENERGIZED,
    confirmation: list[str] | None = None,
    discharges: int = 2,
) -> MachineSummary:
    return MachineSummary(
        risk_level=level,
        level_since=0.0,
        risk_score=0,
        fire_class_hint=None,
        isolation_state=isolation,
        derate_percent=100,
        suppression_state=SuppressionState.READY,
        discharges_left=discharges,
        confirmation=confirmation or [],
    )


def zctx(
    state: SystemState = SystemState.OBSERVATION,
    machine: MachineSummary | None = None,
    sensor_level: RiskLevel = RiskLevel.NORMAL,
    hvac: HvacMode = HvacMode.NORMAL,
    actions: list[ZoneActionInfo] | None = None,
    calm_since: float | None = None,
    first_response_at: dict[str, float] | None = None,
    man_down: list[str] | None = None,
    sim_time: float = 200.0,
) -> ZoneContext:
    machines = {"SZ-07": machine or ms()}
    return ZoneContext(
        block_id="B1",
        sim_time=sim_time,
        system_state=state,
        state_since=0.0,
        incident_id=None if state == SystemState.OBSERVATION else "INC-B1-1",
        machines=machines,
        zone_sensors=ZoneSensorSummary(co=None, h2=None, smoke=None, level=sensor_level),
        zone_sources=[],
        zone_risk=max_level(sensor_level, *(m.risk_level for m in machines.values())),
        timers=ZoneTimers(
            zone_risk_le_notice_since=calm_since, critical_since={}, first_response_at=first_response_at or {}
        ),
        occupancy=3,
        man_down_ids=man_down or [],
        hvac_mode=hvac,
        actions=actions or [],
        suppression_authority=SuppressionAuthority.ZONE,
        zone_rules=RULES.zone,
        zone_indicators=RULES.zone_indicators,
    )
