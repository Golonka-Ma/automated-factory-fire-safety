from pathlib import Path
from typing import Any

import pytest

from firesafety.agents.decision.contracts import (
    MachineContext,
    MachineSummary,
    ZoneActionInfo,
    ZoneCommand,
    ZoneContext,
    ZoneProposal,
    ZoneSensorSummary,
    ZoneTimers,
)
from firesafety.agents.decision.deterministic.machine import decide_machine
from firesafety.agents.decision.deterministic.zone import decide_zone
from firesafety.agents.decision.guards import check_zone_proposal
from firesafety.common.config import GuardRules, load_config
from firesafety.common.enums import (
    DutyState,
    FireClass,
    HvacMode,
    IsolationState,
    MachineClass,
    RiskLevel,
    SuppressionAuthority,
    SuppressionState,
    SystemState,
    max_level,
)
from firesafety.common.messages import MachineFeatures

RULES = load_config(Path(__file__).resolve().parents[2] / "config").rules
GUARDS = RULES.guards
STRICT_GUARDS = GuardRules(suppress_requires_confirmation=True)


MOTOR = MachineClass.MOTOR
RACK = MachineClass.BATTERY_RACK
OVERLOAD = DutyState.OVERLOAD
PREVENTION, OBSERVATION, ESCALATION = SystemState.PREVENTION, SystemState.OBSERVATION, SystemState.ESCALATION
NOTICE, WARNING, CRITICAL = RiskLevel.NOTICE, RiskLevel.WARNING, RiskLevel.CRITICAL
DERATED, ISOLATED = IsolationState.DERATED, IsolationState.ISOLATED
TWO = ["electrical", "zone_gas"]


def mctx(
    machine_class: MachineClass = MachineClass.CABINET,
    sim_time: float = 100.0,
    episode_start: float | None = None,
    e_max: float = 0.0,
    **features: Any,
) -> MachineContext:
    return MachineContext(
        block_id="B1",
        machine_id="X",
        machine_class=machine_class,
        sim_time=sim_time,
        features=MachineFeatures(**features),
        class_rules=RULES.machine_classes[machine_class],
        indicators=RULES.machine_indicators,
        critical=RULES.critical,
        overload=RULES.overload,
        nodes={},
        published_level=WARNING if episode_start is not None else RiskLevel.NORMAL,
        level_since=0.0,
        warning_episode_start=episode_start,
        warning_episode_e_max=e_max,
        isolation_state=IsolationState.ENERGIZED,
        derate_percent=100,
        suppression_state=SuppressionState.READY,
    )


def warning_episode(sim_time: float, e_max: float) -> MachineContext:
    return mctx(sim_time=sim_time, episode_start=0.0, e_max=e_max, o3=130.0, co=16.0)


MACHINE_CASES = [
    ("nothing", mctx(), RiskLevel.NORMAL),
    ("one NOTICE", mctx(o3=90.0), NOTICE),
    ("one WARNING group gives only NOTICE", mctx(o3=130.0), NOTICE),
    ("two WARNING groups", mctx(o3=130.0, co=16.0), WARNING),
    ("t_max and dT_dt are one group", mctx(t_max=65.0, dT_dt_max=6.0), NOTICE),
    ("arc", mctx(arc_flag=True), CRITICAL),
    ("h2 above 50", mctx(h2=51.0), CRITICAL),
    ("h2 at 50 is not critical", mctx(h2=50.0), NOTICE),
    ("one hot sensor only", mctx(t_max=200.0, t_max_confirmed=None), NOTICE),
    ("two hot sensors", mctx(t_max=200.0, t_max_confirmed=121.0), CRITICAL),
    (
        "planned overload",
        mctx(MOTOR, t_max=85.0, dT_dt_max=3.3, phase_asymmetry=1.0, duty_state=OVERLOAD),
        RiskLevel.NORMAL,
    ),
    ("overload with asymmetry", mctx(MOTOR, t_max=85.0, phase_asymmetry=6.0, duty_state=OVERLOAD), NOTICE),
    ("winding damage", mctx(MOTOR, t_max=92.0, phase_asymmetry=11.0, duty_state=DutyState.RUNNING), WARNING),
    ("warning without improvement", warning_episode(sim_time=130.0, e_max=1.1), CRITICAL),
    ("warning with improvement", warning_episode(sim_time=130.0, e_max=1.3), WARNING),
    ("warning episode too short", warning_episode(sim_time=100.0, e_max=1.1), WARNING),
]


@pytest.mark.parametrize(("name", "ctx", "level"), MACHINE_CASES, ids=[c[0] for c in MACHINE_CASES])
def test_machine_levels(name: str, ctx: MachineContext, level: RiskLevel) -> None:
    assert decide_machine(ctx).risk_level == level


def test_machine_groups_and_reasons() -> None:
    proposal = decide_machine(mctx(o3=130.0, co=16.0, t_max=50.0))
    assert proposal.warning_groups == ["o3", "co"]
    assert set(proposal.notice_groups) == {"thermal", "o3", "co"}
    assert decide_machine(warning_episode(130.0, 1.0)).critical_reasons == ["warning_no_improvement"]
    assert decide_machine(mctx(arc_flag=True, h2=60.0)).critical_reasons == ["arc", "h2"]


@pytest.mark.parametrize(
    ("ctx", "hint"),
    [
        (mctx(RACK, h2=12.0), FireClass.LI_ION),
        (mctx(h2=12.0), None),  # hydrogen on a cabinet is not a Li-ion hint
        (mctx(i_leak=12.0), FireClass.ELECTRICAL),
        (mctx(arc_flag=True), FireClass.ELECTRICAL),
        (mctx(smoke=1.0), FireClass.A),
        (mctx(), None),
    ],
)
def test_fire_class_hint(ctx: MachineContext, hint: FireClass | None) -> None:
    assert decide_machine(ctx).fire_class_hint == hint


# Zone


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
    state: SystemState = OBSERVATION,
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
        incident_id=None if state == OBSERVATION else "INC-B1-1",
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


def act(action: str, machine: str | None, result: str = "DONE", **fields: Any) -> ZoneActionInfo:
    return ZoneActionInfo.model_validate(
        {"action": action, "machine_id": machine, "result": result, "sim_time": 0.0, **fields}
    )


def cmds(proposal: ZoneProposal) -> list[tuple[str, str | None]]:
    return [(c.action, c.machine_id or (c.mode.value if c.mode else None)) for c in proposal.commands]


ISOLATE_DONE = [act("isolate", "SZ-07")]
CONTAINMENT_PENDING = [act("hvac_mode", None, "pending", mode="containment")]


ZONE_CASES = [
    ("calm observation", zctx(machine=ms(NOTICE)), OBSERVATION, []),
    ("enter prevention and derate", zctx(machine=ms(WARNING)), PREVENTION, [("derate", "SZ-07")]),
    (
        "no escalation in the entry step",
        zctx(machine=ms(WARNING), man_down=["W-B1-1"]),
        PREVENTION,
        [("derate", "SZ-07")],
    ),
    ("derate only when energized", zctx(PREVENTION, ms(WARNING, DERATED)), PREVENTION, []),
    (
        "derate not repeated",
        zctx(PREVENTION, ms(WARNING), actions=[act("derate", "SZ-07", "pending", percent=70)]),
        PREVENTION,
        [],
    ),
    (
        "isolate and suppress when confirmed",
        zctx(PREVENTION, ms(CRITICAL, confirmation=TWO)),
        PREVENTION,
        [
            ("isolate", "SZ-07"),
            ("suppress", "SZ-07"),
        ],
    ),
    (
        "no suppress with one source",
        zctx(PREVENTION, ms(CRITICAL, confirmation=["electrical"])),
        PREVENTION,
        [("isolate", "SZ-07")],
    ),
    ("no suppress when empty", zctx(PREVENTION, ms(CRITICAL, ISOLATED, TWO, discharges=0)), PREVENTION, []),
    (
        "containment",
        zctx(PREVENTION, ms(WARNING, DERATED), sensor_level=NOTICE),
        PREVENTION,
        [("hvac_mode", "containment")],
    ),
    (
        "containment not repeated",
        zctx(PREVENTION, ms(WARNING, DERATED), sensor_level=NOTICE, actions=CONTAINMENT_PENDING),
        PREVENTION,
        [],
    ),
    (
        "critical resolved in time",
        zctx(PREVENTION, ms(CRITICAL, ISOLATED), first_response_at={"SZ-07": 150.0}, actions=ISOLATE_DONE),
        PREVENTION,
        [],
    ),
    (
        "critical unresolved",
        zctx(PREVENTION, ms(CRITICAL, ISOLATED), first_response_at={"SZ-07": 140.0}, actions=ISOLATE_DONE),
        ESCALATION,
        [],
    ),
    ("man down", zctx(PREVENTION, ms(WARNING, DERATED), man_down=["W-B1-1"]), ESCALATION, []),
    ("not calm long enough", zctx(PREVENTION, ms(NOTICE, DERATED), calm_since=100.0), PREVENTION, []),
    (
        "back to observation",
        zctx(PREVENTION, ms(NOTICE, DERATED), calm_since=80.0, hvac=HvacMode.CONTAINMENT),
        OBSERVATION,
        [("hvac_mode", "normal")],
    ),
    ("escalated zone does nothing", zctx(ESCALATION, ms(CRITICAL, confirmation=TWO)), ESCALATION, []),
]


@pytest.mark.parametrize(("name", "ctx", "state", "commands"), ZONE_CASES, ids=[c[0] for c in ZONE_CASES])
def test_zone_fsm(name: str, ctx: ZoneContext, state: SystemState, commands: list) -> None:
    proposal = decide_zone(ctx)
    assert proposal.next_state == state
    assert cmds(proposal) == commands


@pytest.mark.parametrize(("name", "ctx", "state", "commands"), ZONE_CASES, ids=[c[0] for c in ZONE_CASES])
def test_deterministic_zone_never_trips_guards(
    name: str, ctx: ZoneContext, state: SystemState, commands: list
) -> None:
    assert check_zone_proposal(ctx, decide_zone(ctx), STRICT_GUARDS).rejections == []


def test_derate_percent_comes_from_rules() -> None:
    assert decide_zone(zctx(machine=ms(WARNING))).commands[0].percent == RULES.zone.derate_percent


# Guards


def _proposal(state: SystemState, *commands: ZoneCommand) -> ZoneProposal:
    return ZoneProposal(next_state=state, commands=list(commands), reason="test")


def test_guard_rejects_illegal_transitions() -> None:
    outcome = check_zone_proposal(zctx(ESCALATION), _proposal(OBSERVATION), GUARDS)
    assert outcome.next_state == ESCALATION and outcome.rejections[0].startswith("G3")
    outcome = check_zone_proposal(zctx(OBSERVATION), _proposal(ESCALATION), GUARDS)
    assert outcome.next_state == OBSERVATION and outcome.rejections[0].startswith("G3")


def test_guard_rejects_foreign_machine_and_incomplete_commands() -> None:
    proposal = _proposal(
        PREVENTION, ZoneCommand(action="isolate", machine_id="R-12"), ZoneCommand(action="hvac_mode")
    )
    outcome = check_zone_proposal(zctx(PREVENTION), proposal, GUARDS)
    assert outcome.commands == []
    assert [r[:2] for r in outcome.rejections] == ["G1", "G1"]


def test_guard_idempotency_of_derate() -> None:
    ctx = zctx(PREVENTION, ms(WARNING), actions=[act("derate", "SZ-07", "DONE", percent=70)])
    derate_70 = ZoneCommand(action="derate", machine_id="SZ-07", percent=70)
    same = check_zone_proposal(ctx, _proposal(PREVENTION, derate_70), GUARDS)
    derate_50 = ZoneCommand(action="derate", machine_id="SZ-07", percent=50)
    deeper = check_zone_proposal(ctx, _proposal(PREVENTION, derate_50), GUARDS)
    assert same.commands == [] and same.rejections[0].startswith("G2")
    assert len(deeper.commands) == 1
    rejected = zctx(PREVENTION, ms(WARNING), actions=[act("isolate", "SZ-07", "REJECTED")])
    isolate = ZoneCommand(action="isolate", machine_id="SZ-07")
    again = check_zone_proposal(rejected, _proposal(PREVENTION, isolate), GUARDS)
    assert len(again.commands) == 1


def test_guard_g5_and_g6() -> None:
    one_source = zctx(PREVENTION, ms(CRITICAL, confirmation=["electrical"]))
    suppress = ZoneCommand(action="suppress", machine_id="SZ-07")
    assert (
        len(check_zone_proposal(one_source, _proposal(PREVENTION, suppress), GUARDS).commands) == 1
    )  # G5 off
    strict = check_zone_proposal(one_source, _proposal(PREVENTION, suppress), STRICT_GUARDS)
    assert strict.commands == [] and strict.rejections[0].startswith("G5")
    escalated = check_zone_proposal(
        zctx(ESCALATION, ms(CRITICAL, confirmation=TWO)), _proposal(ESCALATION, suppress), GUARDS
    )
    assert escalated.commands == [] and escalated.rejections[0].startswith("G6")
