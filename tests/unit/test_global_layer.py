"""Global and crisis layer (P5): factory decider, guards and shell, fire support, evacuation."""

from pathlib import Path
from typing import Any

import pytest

from firesafety.agents.crisis.evacuation import EvacuationAgent
from firesafety.agents.decision.contracts import (
    A4Proposal,
    A4RequestInfo,
    FactoryBlock,
    FactoryCommand,
    FactoryContext,
    FactoryProposal,
    FireOriginInfo,
    FireSupportContext,
)
from firesafety.agents.decision.deterministic.factory import DeterministicFactoryDecider, decide_factory
from firesafety.agents.decision.deterministic.fire_support import (
    DeterministicFireSupportDecider,
    brief_text,
)
from firesafety.agents.decision.factory import FactoryAgent
from firesafety.agents.decision.fire_support import FireSupportAgent
from firesafety.agents.decision.guards import check_factory_proposal
from firesafety.common import topics
from firesafety.common.clock import SimClock
from firesafety.common.config import load_config
from firesafety.common.enums import (
    AckResult,
    DecisionEngine,
    EvacuationMode,
    FireClass,
    IsolationState,
    RequestState,
    RiskLevel,
    SuppressionAgentKind,
    SuppressionAuthority,
    SuppressionState,
    SystemState,
    UtilityState,
)
from firesafety.common.envelope import Envelope, make
from firesafety.common.messages import (
    Ack,
    BriefOrigin,
    EvacuationReport,
    FactoryEmergency,
    MachineFeatures,
    MachineStatus,
    OperatorVeto,
    SuppressionReport,
    SuppressionSummaryItem,
    WorkersStatus,
    ZoneStatus,
)
from firesafety.common.mqtt import FakeBus, Payload

CONFIG = load_config(Path(__file__).resolve().parents[2] / "config")
RULES = CONFIG.rules
ENGINE = DecisionEngine.DETERMINISTIC
MACHINES = {b: sorted(block.machines) for b, block in CONFIG.topology.blocks.items()}
RUN = "R"


OBSERVATION, PREVENTION, ESCALATION = SystemState.OBSERVATION, SystemState.PREVENTION, SystemState.ESCALATION
NORMAL, WARNING, CRITICAL = RiskLevel.NORMAL, RiskLevel.WARNING, RiskLevel.CRITICAL
ACTIVE, CUTOFF = UtilityState.ACTIVE, UtilityState.CUTOFF
FACTORY = SuppressionAuthority.FACTORY


# Factory decider


def fblock(
    state: SystemState = OBSERVATION,
    risk: RiskLevel = NORMAL,
    occupancy: int = 1,
    origin: FireOriginInfo | None = None,
    man_down_since: float | None = None,
    suppress_issued: bool = False,
    ack_at: float | None = None,
    discharges_at_escalation: int | None = None,
    cutoff_issued: bool = False,
) -> FactoryBlock:
    return FactoryBlock(
        system_state=state,
        zone_risk=risk,
        occupancy=occupancy,
        man_down_ids=["W-B2-1"] if man_down_since is not None else [],
        man_down_since=man_down_since,
        escalation_since=200.0 if state == ESCALATION else None,
        fire_origin=origin,
        factory_suppress_issued=suppress_issued,
        factory_suppress_ack_at=ack_at,
        discharges_left_at_escalation=discharges_at_escalation,
        cutoff_issued=cutoff_issued,
        neighbors=[],
    )


def origin(level: RiskLevel = CRITICAL, discharges: int = 1) -> FireOriginInfo:
    return FireOriginInfo(machine_id="R-12", risk_level=level, discharges_left=discharges)


def escalated(**fields: Any) -> FactoryBlock:
    """B2 in ESCALATION with R-12 as the CRITICAL fire origin (one discharge left)."""
    return fblock(ESCALATION, CRITICAL, origin=fields.pop("origin", origin()), **fields)


def fctx(
    b2: FactoryBlock | None = None,
    b1: FactoryBlock | None = None,
    sim_time: float = 300.0,
    evacuate: list[str] | None = None,
    utilities: dict[str, UtilityState] | None = None,
    authority: dict[str, SuppressionAuthority] | None = None,
    a4: bool = False,
) -> FactoryContext:
    zone = SuppressionAuthority.ZONE
    request = A4RequestInfo(
        request_id="A4-INC-B2-1", reason="test", deadline_sim_time=sim_time + 10, state=RequestState.PENDING
    )
    return FactoryContext(
        sim_time=sim_time,
        incident_id="INC-B2-1",
        blocks={"B1": b1 or fblock(), "B2": b2 or fblock()},
        evacuation_mode=EvacuationMode.PARTIAL if evacuate else EvacuationMode.NONE,
        evacuate_blocks=evacuate or [],
        utilities={"B1": ACTIVE, "B2": ACTIVE, **(utilities or {})},
        suppression_authority={"B1": zone, "B2": zone, **(authority or {})},
        evacuation=None,
        a4_request=request if a4 else None,
        factory_rules=RULES.factory,
    )


def handled(**fields: Any) -> FactoryContext:
    """B2 escalated and already evacuated, cut off, under factory authority and suppressed by the factory."""
    b2 = escalated(suppress_issued=True, **fields)
    return fctx(b2, evacuate=["B2"], utilities={"B2": CUTOFF}, authority={"B2": FACTORY})


def actions(p: FactoryProposal) -> list[str]:
    result = [f"evacuate {b}" for b in p.evacuate_blocks]
    result += [f"cutoff {b}" for b in p.cutoff_blocks]
    result += [f"authority {b}" for b in p.take_suppression_authority]
    result += [f"suppress {c.block_id}.{c.machine_id}" for c in p.commands]
    return result + (["a4"] if p.a4_request is not None else [])


RESPONSE = ["evacuate B2", "cutoff B2", "authority B2", "suppress B2.R-12"]
NO_CUTOFF = ["evacuate B2", "authority B2", "suppress B2.R-12"]


FACTORY_CASES = [
    ("no escalation", fctx(fblock(PREVENTION, CRITICAL, origin=origin())), []),
    ("escalated occupied block", fctx(escalated()), RESPONSE),
    ("unoccupied block is not evacuated", fctx(escalated(occupancy=0)), RESPONSE[1:]),
    ("no repeated cutoff while pending", fctx(escalated(cutoff_issued=True)), NO_CUTOFF),
    ("no factory suppress without agent", fctx(escalated(origin=origin(discharges=0))), RESPONSE[:3]),
    ("everything already done", handled(), []),
    ("propagation", fctx(escalated(), fblock(PREVENTION, WARNING)), [*RESPONSE, "a4"]),
    ("man down for 30 s", handled(man_down_since=270.0), ["a4"]),
    ("man down for 25 s", handled(man_down_since=275.0), []),
    ("still critical 60 s after the factory suppression", handled(ack_at=240.0), ["a4"]),
    ("still critical 59 s after the factory suppression", handled(ack_at=241.0), []),
    ("origin no longer critical", handled(ack_at=200.0, origin=origin(WARNING)), []),
    ("nothing left at escalation", handled(discharges_at_escalation=0), ["a4"]),
    ("zone suppression does not start the timer", handled(discharges_at_escalation=1), []),
]


@pytest.mark.parametrize(("name", "ctx", "expected"), FACTORY_CASES, ids=[c[0] for c in FACTORY_CASES])
def test_factory_decider(name: str, ctx: FactoryContext, expected: list[str]) -> None:
    assert actions(decide_factory(ctx)) == expected


@pytest.mark.parametrize(("name", "ctx", "expected"), FACTORY_CASES, ids=[c[0] for c in FACTORY_CASES])
def test_deterministic_factory_never_trips_guards(
    name: str, ctx: FactoryContext, expected: list[str]
) -> None:
    assert check_factory_proposal(ctx, decide_factory(ctx), MACHINES).rejections == []


def test_no_second_a4_request_in_an_incident() -> None:
    ctx = fctx(escalated(), fblock(PREVENTION, WARNING), a4=True)
    assert decide_factory(ctx).a4_request is None


def test_factory_guards() -> None:
    ctx = fctx(escalated(cutoff_issued=True, suppress_issued=True), a4=True)
    wrong_block = FactoryCommand(block_id="B2", machine_id="SZ-07")
    repeated = FactoryCommand(block_id="B2", machine_id="R-12")
    proposal = FactoryProposal(
        evacuate_blocks=["B1", "B9"],
        cutoff_blocks=["B1", "B2"],
        commands=[wrong_block, repeated],
        a4_request=A4Proposal(reason="again"),
        reason="test",
    )
    outcome = check_factory_proposal(ctx, proposal, MACHINES)
    assert [r.split(":")[0] for r in outcome.rejections] == ["G7", "G1", "G7", "G2", "G1", "G2", "G2"]
    assert outcome.evacuate_blocks == [] and outcome.cutoff_blocks == [] and outcome.commands == []
    assert outcome.a4_request is None


# Shell helpers


def _env() -> tuple[FakeBus, SimClock]:
    clock = SimClock()
    clock.run_id = RUN
    return FakeBus(), clock


async def _publish(
    bus: FakeBus, clock: SimClock, topic: str, model: type[Envelope], t: float, **fields: Any
) -> Envelope:
    clock.now = t
    message = make(model, src="test", sim_time=t, run_id=RUN, **fields)
    await bus.publish(topic, message)
    return message


def _payloads(bus: FakeBus, topic: str) -> list[Payload]:
    return [payload for _, payload in bus.messages(topic)]


async def _zone(
    bus: FakeBus,
    clock: SimClock,
    t: float,
    block: str,
    state: SystemState,
    risk: RiskLevel,
    fire_origin: str | None = None,
    occupancy: int = 1,
) -> None:
    fields = {
        "system_state": state,
        "state_since": t,
        "zone_risk": risk,
        "incident_id": None if state == OBSERVATION else f"INC-{block}-1",
        "fire_detected": fire_origin is not None,
        "fire_origin": {"machine_id": fire_origin, "confidence": 0.67} if fire_origin else None,
        "occupancy": occupancy,
    }
    await _publish(bus, clock, topics.block_status(block), ZoneStatus, t, **fields)


async def _machine(
    bus: FakeBus,
    clock: SimClock,
    t: float,
    ref: str,
    level: RiskLevel,
    discharges: int = 1,
    isolation: IsolationState = IsolationState.ENERGIZED,
    fire_class: FireClass | None = None,
) -> None:
    block, machine = ref.split(".")
    fields = {
        "risk_level": level,
        "fire_class_hint": fire_class,
        "reason": "test",
        "risk_score": 90 if level == CRITICAL else 10,
        "level_since": t,
        "features": MachineFeatures(),
        "isolation_state": isolation,
        "discharges_left": discharges,
    }
    await _publish(bus, clock, topics.machine_status(block, machine), MachineStatus, t, **fields)


# Factory Agent


async def _factory() -> tuple[FakeBus, SimClock, FactoryAgent]:
    bus, clock = _env()
    agent = FactoryAgent(DeterministicFactoryDecider(), bus, clock, CONFIG, ENGINE)
    await agent.start()
    return bus, clock, agent


def _commands(bus: FakeBus) -> list[tuple[str, str]]:
    return [(t, p["authority_level"]) for t, p in bus.messages(topics.CMD_ALL)]


async def test_factory_incident_opens_and_clears() -> None:
    bus, clock, factory = await _factory()
    await _machine(bus, clock, 200.0, "B2.R-12", CRITICAL)
    suppress_ack = topics.ack_for(topics.cmd_machine("B2", "R-12", "suppress"))
    # a zone suppression ack before the escalation is not a factory suppression
    await _publish(bus, clock, suppress_ack, Ack, 205.0, cmd_msg_id="zone-command", result=AckResult.DONE)
    await _zone(bus, clock, 210.0, "B2", ESCALATION, CRITICAL, fire_origin="R-12")
    assert factory.incident_id == "INC-B2-1"
    assert factory.context().blocks["B2"].discharges_left_at_escalation == 1
    emergency = _payloads(bus, topics.FACTORY_EMERGENCY)[-1]
    assert (emergency["evacuation_mode"], emergency["evacuate_blocks"]) == ("partial", ["B2"])
    assert emergency["suppression_authority"]["B2"] == "factory"
    assert _commands(bus) == [
        (topics.cmd_utilities_cutoff("B2"), "A3"),
        (topics.cmd_machine("B2", "R-12", "suppress"), "A3"),
    ]
    assert factory.context().blocks["B2"].factory_suppress_ack_at is None

    (cutoff, _), (suppress, _) = bus.messages(topics.CMD_ALL)
    cutoff_id, suppress_id = (p["msg_id"] for _, p in bus.messages(topics.CMD_ALL))
    done = {"result": AckResult.DONE}
    await _publish(bus, clock, topics.ack_for(cutoff), Ack, 211.0, cmd_msg_id=cutoff_id, **done)
    await _publish(bus, clock, topics.ack_for(suppress), Ack, 212.0, cmd_msg_id=suppress_id, **done)
    assert _payloads(bus, topics.FACTORY_EMERGENCY)[-1]["utilities"]["B2"] == "CUTOFF"
    assert factory.context().blocks["B2"].factory_suppress_ack_at == 212.0

    await _zone(bus, clock, 400.0, "B2", OBSERVATION, NORMAL)  # operator reset of the zone
    assert factory.incident_id is None
    emergency = _payloads(bus, topics.FACTORY_EMERGENCY)[-1]
    assert emergency["incident_id"] is None and emergency["evacuation_mode"] == "none"
    assert set(emergency["utilities"].values()) == {"ACTIVE"}
    assert set(emergency["suppression_authority"].values()) == {"zone"}
    assert emergency["psp_called"] is False


async def _a4_requested() -> tuple[FakeBus, SimClock, FactoryAgent]:
    """B1 at WARNING, then B2 escalates at 210 s: an A4 request with the deadline 240 s."""
    bus, clock, factory = await _factory()
    await _machine(bus, clock, 200.0, "B2.R-12", CRITICAL)
    await _zone(bus, clock, 205.0, "B1", PREVENTION, WARNING)
    await _zone(bus, clock, 210.0, "B2", ESCALATION, CRITICAL, fire_origin="R-12")
    requests = _payloads(bus, topics.FACTORY_OPERATOR_REQUEST)
    assert [(r["state"], r["deadline_sim_time"]) for r in requests] == [("pending", 240.0)]
    assert "propagation" in requests[0]["reason"]
    return bus, clock, factory


async def test_a4_countdown_executes_at_the_deadline() -> None:
    bus, clock, factory = await _a4_requested()
    clock.now = 239.0
    await factory.on_tick(239.0)
    assert len(_payloads(bus, topics.FACTORY_OPERATOR_REQUEST)) == 1
    clock.now = 240.0
    await factory.on_tick(240.0)
    assert _payloads(bus, topics.FACTORY_OPERATOR_REQUEST)[-1]["state"] == "executed"
    emergency = _payloads(bus, topics.FACTORY_EMERGENCY)[-1]
    assert (emergency["evacuation_mode"], emergency["evacuate_blocks"]) == ("full", ["B1", "B2"])
    assert emergency["psp_called"] is True
    cutoffs = [(t, a) for t, a in _commands(bus) if topics.parse(t).subject == "utilities"]
    assert cutoffs == [(topics.cmd_utilities_cutoff("B2"), "A3"), (topics.cmd_utilities_cutoff("B1"), "A4")]
    status = _payloads(bus, topics.FACTORY_STATUS)[-1]
    assert status["system_state"] == "ESCALATION"
    assert status["blocks"] == {"B1": "PREVENTION", "B2": "ESCALATION"}


async def test_a4_veto_before_the_deadline() -> None:
    bus, clock, factory = await _a4_requested()
    await _publish(bus, clock, topics.OPERATOR_VETO, OperatorVeto, 220.0)
    clock.now = 240.0
    await factory.on_tick(240.0)
    assert [r["state"] for r in _payloads(bus, topics.FACTORY_OPERATOR_REQUEST)] == ["pending", "vetoed"]
    emergency = _payloads(bus, topics.FACTORY_EMERGENCY)[-1]
    assert emergency["evacuation_mode"] == "partial" and emergency["psp_called"] is False
    assert topics.cmd_utilities_cutoff("B1") not in [t for t, _ in _commands(bus)]


# Fire Support Agent


BRIEF_CONTEXT = FireSupportContext(
    incident_id="INC-B2-1",
    sim_time=300.0,
    origin=BriefOrigin(block="B2", machine="R-12", fire_class=FireClass.LI_ION),
    detected_at=165.0,
    affected_blocks=["B1", "B2"],
    missing_persons_count=2,
    man_down_ids=["W-B2-1"],
    energized_circuits=["B1.SZ-07", "B1"],
    hazmat_inventory=["B2: Li-ion cells"],
    suppression_summary=[
        SuppressionSummaryItem(
            machine="B2.R-12", agent=SuppressionAgentKind.WATER_MIST, discharges_used=2, discharges_left=0
        )
    ],
)


def test_brief_template_contains_every_fact() -> None:
    text = brief_text(BRIEF_CONTEXT)
    for fact in (
        "R-12 in B2 (LI_ION)",
        "t=165s",
        "Affected blocks: B1, B2",
        "B2.R-12 WATER_MIST 2 used, 0 left",
        "Persons unaccounted: 2",
        "Energized: B1.SZ-07, B1",
        "Hazmat: B2: Li-ion cells",
    ):
        assert fact in text


async def test_fire_support_brief_facts() -> None:
    bus, clock = _env()
    agent = FireSupportAgent(DeterministicFireSupportDecider(), bus, clock, CONFIG, ENGINE)
    await agent.start()
    isolated = IsolationState.ISOLATED
    await _machine(bus, clock, 150.0, "B2.R-12", CRITICAL, isolation=isolated, fire_class=FireClass.LI_ION)
    await _machine(bus, clock, 150.0, "B1.M1", NORMAL, isolation=isolated)
    await _machine(bus, clock, 150.0, "B1.SZ-07", NORMAL)
    await _zone(bus, clock, 165.0, "B2", PREVENTION, CRITICAL, fire_origin="R-12")
    await _zone(bus, clock, 210.0, "B2", ESCALATION, CRITICAL, fire_origin="R-12")
    await _zone(bus, clock, 280.0, "B1", PREVENTION, WARNING)
    report = {"target": "B2.R-12", "ordered_by": "zone.B2", "agent": SuppressionAgentKind.WATER_MIST}
    for t, left in ((161.0, 1), (212.0, 0)):
        state = {"suppression_state": SuppressionState.DISCHARGED, "discharges_left": left}
        await _publish(bus, clock, topics.EMERGENCY_SUPPRESSION, SuppressionReport, t, **report, **state)
    evacuation = {"evacuation_mode": EvacuationMode.FULL, "persons_to_evacuate": 4, "persons_safe": 2}
    await _publish(bus, clock, topics.EMERGENCY_EVACUATION, EvacuationReport, 299.0, **evacuation)
    assert bus.messages("factory/brief/+") == []

    emergency = {
        "incident_id": "INC-B2-1",
        "evacuation_mode": EvacuationMode.FULL,
        "evacuate_blocks": ["B1", "B2"],
        "utilities": {"B1": ACTIVE, "B2": CUTOFF},
        "psp_called": True,
    }
    await _publish(bus, clock, topics.FACTORY_EMERGENCY, FactoryEmergency, 300.0, **emergency)
    ((topic, brief),) = bus.messages("factory/brief/+")
    assert topic == topics.factory_brief("INC-B2-1")
    assert brief["origin"] == {"block": "B2", "machine": "R-12", "fire_class": "LI_ION"}
    assert brief["affected_blocks"] == ["B1", "B2"]
    assert brief["missing_persons_count"] == 2
    assert brief["energized_circuits"] == ["B1.M3", "B1.SZ-07", "B2.R-13", "B1"]
    assert brief["hazmat_inventory"] == ["B2: Li-ion cells", "B2: N2 cylinders"]
    assert brief["suppression_summary"] == [
        {"machine": "B2.R-12", "agent": "WATER_MIST", "discharges_used": 2, "discharges_left": 0}
    ]
    assert "detected at t=165s" in brief["origin_and_spread"]

    clock.now = 310.0
    await agent.on_tick(310.0)
    assert len(bus.messages("factory/brief/+")) == 1  # no fact changed
    evacuation["persons_safe"] = 4
    await _publish(bus, clock, topics.EMERGENCY_EVACUATION, EvacuationReport, 311.0, **evacuation)
    await agent.on_tick(311.0)
    briefs = _payloads(bus, "factory/brief/+")
    assert len(briefs) == 2 and briefs[-1]["missing_persons_count"] == 0


# Evacuation Agent


async def test_evacuation_report() -> None:
    bus, clock = _env()
    agent = EvacuationAgent(bus, clock, CONFIG)
    await agent.start()
    workers = {"B1": (3, 0, []), "B2": (1, 0, ["W-B2-1"])}
    for block, (occupancy, safe, man_down) in workers.items():
        fields = {"occupancy": occupancy, "at_assembly": safe, "man_down_ids": man_down}
        await _publish(bus, clock, topics.workers(block), WorkersStatus, 210.0, **fields)
    await _zone(bus, clock, 210.0, "B1", PREVENTION, WARNING)
    await _zone(bus, clock, 210.0, "B2", ESCALATION, CRITICAL)
    emergency = {
        "incident_id": "INC-B2-1",
        "evacuation_mode": EvacuationMode.PARTIAL,
        "evacuate_blocks": ["B2"],
    }
    await _publish(bus, clock, topics.FACTORY_EMERGENCY, FactoryEmergency, 211.0, **emergency)
    report = _payloads(bus, topics.EMERGENCY_EVACUATION)[-1]
    assert (report["evacuation_mode"], report["blocks"]) == ("partial", ["B2"])
    assert report["avoid_blocks"] == ["B1", "B2"]
    assert (report["persons_to_evacuate"], report["persons_safe"]) == (1, 0)
    assert report["man_down_ids"] == ["W-B2-1"]

    fields = {"occupancy": 0, "at_assembly": 1, "man_down_ids": []}
    await _publish(bus, clock, topics.workers("B2"), WorkersStatus, 216.0, **fields)
    await agent.on_tick(216.0)
    report = _payloads(bus, topics.EMERGENCY_EVACUATION)[-1]
    assert (report["persons_to_evacuate"], report["persons_safe"]) == (1, 1)

    emergency.update(evacuation_mode=EvacuationMode.FULL, evacuate_blocks=["B1", "B2"])
    await _publish(bus, clock, topics.FACTORY_EMERGENCY, FactoryEmergency, 300.0, **emergency)
    report = _payloads(bus, topics.EMERGENCY_EVACUATION)[-1]
    assert (report["blocks"], report["persons_to_evacuate"]) == (["B1", "B2"], 4)

    count = len(bus.messages(topics.EMERGENCY_EVACUATION))
    emergency.update(incident_id=None, evacuation_mode=EvacuationMode.NONE, evacuate_blocks=[])
    await _publish(bus, clock, topics.FACTORY_EMERGENCY, FactoryEmergency, 400.0, **emergency)
    await agent.on_tick(401.0)
    assert len(bus.messages(topics.EMERGENCY_EVACUATION)) == count
