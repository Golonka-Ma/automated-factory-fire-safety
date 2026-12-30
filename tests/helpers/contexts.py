"""Decision contexts shared by deterministic and LangGraph tests, and golden cases per agent type."""

from pathlib import Path
from typing import Any

from pydantic import BaseModel

from firesafety.agents.decision.contracts import (
    FactoryBlock,
    FactoryContext,
    FireOriginInfo,
    FireSupportContext,
    MachineContext,
    MachineSummary,
    ZoneActionInfo,
    ZoneContext,
    ZoneSensorSummary,
    ZoneTimers,
)
from firesafety.common.config import load_config
from firesafety.common.enums import (
    DutyState,
    EvacuationMode,
    FireClass,
    HvacMode,
    IsolationState,
    MachineClass,
    RiskLevel,
    SuppressionAgentKind,
    SuppressionAuthority,
    SuppressionState,
    SystemState,
    UtilityState,
    max_level,
)
from firesafety.common.messages import BriefOrigin, MachineFeatures, SuppressionSummaryItem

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


def mctx(
    machine_class: MachineClass = MachineClass.CABINET, sim_time: float = 100.0, **features: Any
) -> MachineContext:
    return MachineContext(
        block_id="B1",
        machine_id="SZ-07",
        machine_class=machine_class,
        sim_time=sim_time,
        features=MachineFeatures(**features),
        class_rules=RULES.machine_classes[machine_class],
        indicators=RULES.machine_indicators,
        critical=RULES.critical,
        overload=RULES.overload,
        nodes={},
        published_level=RiskLevel.NORMAL,
        level_since=0.0,
        warning_episode_start=None,
        warning_episode_e_max=0.0,
        isolation_state=IsolationState.ENERGIZED,
        derate_percent=100,
        suppression_state=SuppressionState.READY,
    )


def fblock(
    state: SystemState = SystemState.OBSERVATION,
    risk: RiskLevel = RiskLevel.NORMAL,
    occupancy: int = 1,
    origin: FireOriginInfo | None = None,
    **fields: Any,
) -> FactoryBlock:
    values: dict[str, Any] = {
        "system_state": state,
        "zone_risk": risk,
        "occupancy": occupancy,
        "man_down_ids": [],
        "man_down_since": None,
        "escalation_since": 200.0 if state == SystemState.ESCALATION else None,
        "fire_origin": origin,
        "factory_suppress_issued": False,
        "factory_suppress_ack_at": None,
        "discharges_left_at_escalation": None,
        "cutoff_issued": False,
        "neighbors": [],
    }
    return FactoryBlock(**{**values, **fields})


def fctx(
    b1: FactoryBlock | None = None, b2: FactoryBlock | None = None, sim_time: float = 220.0
) -> FactoryContext:
    zone = SuppressionAuthority.ZONE
    return FactoryContext(
        sim_time=sim_time,
        incident_id="INC-B2-1",
        blocks={"B1": b1 or fblock(), "B2": b2 or fblock()},
        evacuation_mode=EvacuationMode.NONE,
        evacuate_blocks=[],
        utilities={"B1": UtilityState.ACTIVE, "B2": UtilityState.ACTIVE},
        suppression_authority={"B1": zone, "B2": zone},
        evacuation=None,
        a4_request=None,
        factory_rules=RULES.factory,
    )


def escalated_b2() -> FactoryBlock:
    """B2 in ESCALATION with R-12 as the CRITICAL fire origin (one discharge left)."""
    origin = FireOriginInfo(machine_id="R-12", risk_level=RiskLevel.CRITICAL, discharges_left=1)
    return fblock(SystemState.ESCALATION, RiskLevel.CRITICAL, origin=origin)


def brief_ctx() -> FireSupportContext:
    return FireSupportContext(
        incident_id="INC-B2-1",
        sim_time=302.0,
        origin=BriefOrigin(block="B2", machine="R-12", fire_class=FireClass.LI_ION),
        detected_at=160.0,
        affected_blocks=["B1", "B2"],
        missing_persons_count=1,
        man_down_ids=[],
        energized_circuits=["B1.M1", "B1.M3", "B1"],
        hazmat_inventory=["B2: Li-ion cells", "B2: N2 cylinders"],
        suppression_summary=[
            SuppressionSummaryItem(
                machine="B2.R-12", agent=SuppressionAgentKind.WATER_MIST, discharges_used=2, discharges_left=0
            )
        ],
    )


# Golden cases: one context per rule worth checking, for every agent type (LLM tests compare with Stage 1).
CASES: dict[str, list[tuple[str, BaseModel]]] = {
    "machine": [
        ("normal", mctx(o3=20.0, co=2.0)),
        ("one-notice", mctx(o3=90.0)),
        ("two-warnings", mctx(o3=130.0, co=16.0)),
        ("arc", mctx(arc_flag=True)),
        ("hydrogen", mctx(MachineClass.BATTERY_RACK, h2=52.0)),
        (
            "planned-overload",
            mctx(MachineClass.MOTOR, t_max=85.0, phase_asymmetry=1.0, duty_state=DutyState.OVERLOAD),
        ),
    ],
    "zone": [
        ("calm", zctx(machine=ms(RiskLevel.NOTICE))),
        ("warning", zctx(machine=ms(RiskLevel.WARNING))),
        (
            "critical-confirmed",
            zctx(machine=ms(RiskLevel.CRITICAL, confirmation=["electrical", "machine_gas"])),
        ),
        (
            "unresolved-critical",
            zctx(
                SystemState.PREVENTION,
                machine=ms(RiskLevel.CRITICAL, IsolationState.ISOLATED, ["electrical", "machine_gas"]),
                first_response_at={"SZ-07": 130.0},
            ),
        ),
    ],
    "factory": [
        ("escalated", fctx(b2=escalated_b2())),
        ("propagation", fctx(b1=fblock(risk=RiskLevel.WARNING, occupancy=3), b2=escalated_b2())),
    ],
    "fire_support": [("brief", brief_ctx())],
}
