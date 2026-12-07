"""Shell tests of the local layer (P4): Machine Agent, Zone Agent and Suppression Agent on a FakeBus."""

from pathlib import Path
from typing import Any

from firesafety.agents.crisis.suppression import SuppressionAgent
from firesafety.agents.decision.deterministic.machine import DeterministicMachineDecider
from firesafety.agents.decision.deterministic.zone import DeterministicZoneDecider
from firesafety.agents.decision.machine import MachineAgent
from firesafety.agents.decision.zone import ZoneAgent
from firesafety.common import topics
from firesafety.common.clock import SimClock
from firesafety.common.config import load_config
from firesafety.common.enums import (
    AckResult,
    AuthorityLevel,
    DecisionEngine,
    DutyState,
    HealthVerdict,
    IsolationState,
    RiskLevel,
    SuppressionAgentKind,
    SuppressionAuthority,
    SuppressionState,
    SystemState,
)
from firesafety.common.envelope import Envelope, make
from firesafety.common.messages import (
    Ack,
    Command,
    EnergyReading,
    FactoryEmergency,
    GasReading,
    MachineFeatures,
    MachineStatus,
    OperatorReset,
    SuppressionReport,
    TemperatureReading,
    Verdict,
    ZoneGasReading,
)
from firesafety.common.mqtt import FakeBus, Payload

CONFIG = load_config(Path(__file__).resolve().parents[2] / "config")
ENGINE = DecisionEngine.DETERMINISTIC
SZ07 = CONFIG.topology.machine("B1", "SZ-07")
RUN = "R"
NORMAL_GAS = {"co": 2.0, "co2": 450.0, "o3": 20.0, "h2": 0.0, "smoke": 0.0}
MACHINE_STATUS = topics.machine_status("B1", "SZ-07")
SUPPRESS = topics.cmd_machine("B1", "SZ-07", "suppress")


def _env() -> tuple[FakeBus, SimClock]:
    clock = SimClock()
    clock.run_id = RUN
    return FakeBus(), clock


async def _publish(
    bus: FakeBus, clock: SimClock, topic: str, model: type[Envelope], t: float, **fields: Any
) -> Envelope:
    """Publish a message from a test peer at sim time `t` (the clock follows)."""
    clock.now = t
    message = make(model, src="test", sim_time=t, run_id=RUN, **fields)
    await bus.publish(topic, message)
    return message


def _payloads(bus: FakeBus, topic: str) -> list[Payload]:
    return [payload for _, payload in bus.messages(topic)]


# Machine Agent


async def _machine() -> tuple[FakeBus, SimClock, MachineAgent]:
    bus, clock = _env()
    agent = MachineAgent(SZ07, DeterministicMachineDecider(), bus, clock, CONFIG, ENGINE)
    await agent.start()
    return bus, clock, agent


async def _gas(bus: FakeBus, clock: SimClock, t: float, **values: float) -> None:
    topic = topics.machine_reading("B1", "SZ-07", "gases")
    await _publish(bus, clock, topic, GasReading, t, sensors={"G1": {**NORMAL_GAS, **values}})


async def test_machine_hysteresis_and_traces() -> None:
    bus, clock, agent = await _machine()
    trace_topic = topics.trace(agent.agent_id)
    await _gas(bus, clock, 1.0)
    assert agent.level == RiskLevel.NORMAL
    assert bus.messages(trace_topic) == []  # calm shortcut: the decider is skipped

    await _gas(bus, clock, 10.0, o3=130.0, co=16.0)
    assert agent.level == RiskLevel.WARNING
    assert _payloads(bus, MACHINE_STATUS)[-1]["risk_level"] == "WARNING"
    assert len(bus.messages(trace_topic)) == 1

    await _gas(bus, clock, 20.0)
    assert agent.level == RiskLevel.WARNING  # lower proposal, held by hysteresis
    assert "held" in _payloads(bus, MACHINE_STATUS)[-1]["reason"]
    await _gas(bus, clock, 49.0)
    assert agent.level == RiskLevel.WARNING
    await _gas(bus, clock, 50.0)
    assert agent.level == RiskLevel.NORMAL


async def test_machine_features_use_verdicts_and_substitutes() -> None:
    bus, clock, agent = await _machine()
    topic = topics.machine_reading("B1", "SZ-07", "temperature")
    sensors = {"T1": {"value": 150.0}, "T2": {"value": 47.0}, "T3": {"value": 48.0}}
    await _publish(bus, clock, topic, TemperatureReading, 5.0, sensors=sensors)
    verdict = {
        "verdict": HealthVerdict.QUARANTINED,
        "reason": "deviation",
        "quality": 0.0,
        "substitute_value": 47.5,
    }
    await _publish(bus, clock, topics.health_verdict("B1.SZ-07.T1"), Verdict, 6.0, **verdict)
    features, degraded, _ = agent.features()
    assert (features.t_max, features.t_max_confirmed) == (48.0, 47.0)
    assert degraded == ["B1.SZ-07.T1"]


async def test_machine_isolation_state_from_acks() -> None:
    bus, clock, agent = await _machine()
    derate_topic = topics.cmd_machine("B1", "SZ-07", "derate")
    command = {"authority_level": AuthorityLevel.A2, "params": {"percent": 70}, "reason": "test"}
    derate = await _publish(bus, clock, derate_topic, Command, 1.0, **command)
    ack = {"cmd_msg_id": derate.msg_id, "result": AckResult.DONE}
    await _publish(bus, clock, topics.ack_for(derate_topic), Ack, 1.5, **ack)
    assert (agent.isolation_state, agent.derate_percent) == (IsolationState.DERATED, 70)
    status = _payloads(bus, MACHINE_STATUS)[-1]
    assert (status["isolation_state"], status["derate_percent"]) == ("DERATED", 70)

    cutoff_ack = topics.ack_for(topics.cmd_utilities_cutoff("B1"))
    await _publish(bus, clock, cutoff_ack, Ack, 2.0, cmd_msg_id="cutoff", result=AckResult.DONE)
    assert agent.isolation_state == IsolationState.ISOLATED


async def test_machine_arc_is_critical_and_an_electrical_source() -> None:
    bus, clock, agent = await _machine()
    energy = {
        "i_rms": [15.0, 15.0, 15.0],
        "u_rms": [230.0, 230.0, 230.0],
        "phase_asymmetry": 0.0,
        "i_leak": 4.0,
        "arc_flag": True,
        "duty_state": DutyState.RUNNING,
    }
    topic = topics.machine_reading("B1", "SZ-07", "energy")
    await _publish(bus, clock, topic, EnergyReading, 10.0, **energy)
    assert agent.level == RiskLevel.CRITICAL
    clock.now = 15.0
    assert "electrical" in agent.sources(agent.features()[0])
    clock.now = 25.0  # the arc is older than sources.arc_recent_s
    assert "electrical" not in agent.sources(agent.features()[0])


async def test_machine_suppression_report() -> None:
    bus, clock, agent = await _machine()
    report = {
        "target": "B1.SZ-07",
        "ordered_by": "zone.B1",
        "agent": SuppressionAgentKind.N2,
        "suppression_state": SuppressionState.DISCHARGED,
    }
    topic = topics.EMERGENCY_SUPPRESSION
    await _publish(bus, clock, topic, SuppressionReport, 1.0, discharges_left=1, **report)
    assert (agent.suppression_state, agent.discharges_left) == (SuppressionState.READY, 1)
    await _publish(bus, clock, topic, SuppressionReport, 2.0, discharges_left=0, **report)
    assert agent.suppression_state == SuppressionState.DISCHARGED


# Zone Agent


async def _zone() -> tuple[FakeBus, SimClock, ZoneAgent]:
    bus, clock = _env()
    agent = ZoneAgent("B1", DeterministicZoneDecider(), bus, clock, CONFIG, ENGINE)
    await agent.start()
    return bus, clock, agent


async def _status(
    bus: FakeBus,
    clock: SimClock,
    t: float,
    level: RiskLevel,
    sources: list[str] | None = None,
    isolation: IsolationState = IsolationState.ENERGIZED,
) -> None:
    """Publish a status of SZ-07 as its Machine Agent would."""
    fields = {
        "risk_level": level,
        "reason": "test",
        "risk_score": 90 if level == RiskLevel.CRITICAL else 10,
        "level_since": t,
        "machine_sources": sources or [],
        "features": MachineFeatures(),
        "isolation_state": isolation,
        "discharges_left": 2,
    }
    await _publish(bus, clock, MACHINE_STATUS, MachineStatus, t, **fields)


def _commands(bus: FakeBus) -> list[tuple[str, Payload]]:
    return bus.messages(topics.CMD_ALL)


async def test_zone_enters_prevention_and_derates_once() -> None:
    bus, clock, zone = await _zone()
    await _status(bus, clock, 90.0, RiskLevel.WARNING)
    assert zone.state == SystemState.PREVENTION
    assert zone.incident_id == "INC-B1-1"
    ((topic, command),) = _commands(bus)
    assert topic == topics.cmd_machine("B1", "SZ-07", "derate")
    assert command["params"] == {"percent": 70}
    assert (command["authority_level"], command["incident_id"]) == ("A2", "INC-B1-1")
    assert _payloads(bus, topics.block_status("B1"))[-1]["system_state"] == "PREVENTION"

    await _status(bus, clock, 91.0, RiskLevel.WARNING)
    assert len(_commands(bus)) == 1  # not repeated while pending
    ack = {"cmd_msg_id": command["msg_id"], "result": AckResult.DONE}
    await _publish(bus, clock, topics.ack_for(topic), Ack, 91.5, **ack)
    assert zone.actions[0].result == "DONE"


async def test_zone_isolates_and_suppresses_a_confirmed_critical_machine() -> None:
    bus, clock, zone = await _zone()
    await _status(bus, clock, 135.0, RiskLevel.CRITICAL, ["electrical", "machine_gas"])
    sent = [(topics.parse(t).action, p["authority_level"]) for t, p in _commands(bus)]
    assert sent == [("isolate", "A2"), ("suppress", "A3")]
    status = _payloads(bus, topics.block_status("B1"))[-1]
    assert status["fire_detected"] is True
    assert status["fire_origin"]["machine_id"] == "SZ-07"


async def test_zone_returns_to_observation_after_calm_period() -> None:
    bus, clock, zone = await _zone()
    await _status(bus, clock, 90.0, RiskLevel.WARNING)
    await _status(bus, clock, 100.0, RiskLevel.NOTICE, isolation=IsolationState.DERATED)
    clock.now = 219.0  # return_to_observation_s = 120 after t = 100
    await zone.on_tick(219.0)
    assert zone.state == SystemState.PREVENTION
    clock.now = 220.0
    await zone.on_tick(220.0)
    assert zone.state == SystemState.OBSERVATION
    assert zone.incident_id is None


async def test_zone_operator_reset() -> None:
    bus, clock, zone = await _zone()
    await _status(bus, clock, 90.0, RiskLevel.WARNING)
    await _status(bus, clock, 95.0, RiskLevel.WARNING, isolation=IsolationState.DERATED)
    await _publish(bus, clock, topics.OPERATOR_RESET, OperatorReset, 100.0, target="B1")
    assert zone.state == SystemState.OBSERVATION
    assert zone.incident_id is None
    assert _commands(bus)[-1][0] == topics.cmd_machine("B1", "SZ-07", "reset")


async def test_zone_sensor_level_and_sources() -> None:
    bus, clock, zone = await _zone()
    sensors = {
        "ZG1": {"co": 6.0, "h2": 0.0, "smoke": 0.0},
        "ZG2": {"co": 1.0, "h2": 0.0, "smoke": 0.6},
    }
    await _publish(bus, clock, topics.zone_gases("B1"), ZoneGasReading, 10.0, sensors=sensors)
    summary, sources, _ = zone.zone_sensors()
    assert (summary.co, summary.smoke, summary.level) == (6.0, 0.6, RiskLevel.NOTICE)
    assert sources == ["zone_gas", "zone_smoke"]


# Suppression Agent


async def _suppression() -> tuple[FakeBus, SimClock, SuppressionAgent]:
    bus, clock = _env()
    agent = SuppressionAgent(bus, clock, CONFIG)
    await agent.start()
    return bus, clock, agent


async def _suppress(bus: FakeBus, clock: SimClock, t: float, src: str = "zone.B1") -> None:
    clock.now = t
    command = make(Command, src=src, sim_time=t, run_id=RUN, authority_level=AuthorityLevel.A3, reason="fire")
    await bus.publish(SUPPRESS, command)


async def _act_ack(bus: FakeBus, clock: SimClock, t: float) -> None:
    act_msg_id = bus.messages(topics.ACT_ALL)[-1][1]["msg_id"]
    topic = topics.ack_for(topics.act_discharge("B1", "SZ-07"))
    await _publish(bus, clock, topic, Ack, t, cmd_msg_id=act_msg_id, result=AckResult.DONE)


def _acks(bus: FakeBus) -> list[tuple[str, str]]:
    return [(p["result"], p["detail"]) for p in _payloads(bus, topics.ack_for(SUPPRESS))]


async def test_suppression_discharges_until_depleted() -> None:
    bus, clock, _ = await _suppression()
    for k in range(2):
        await _suppress(bus, clock, 10.0 + k)
        assert bus.messages(topics.ACT_ALL)[-1][1]["params"] == {"agent": "N2"}
        await _act_ack(bus, clock, 10.5 + k)
    reports = _payloads(bus, topics.EMERGENCY_SUPPRESSION)
    states = [(r["suppression_state"], r["discharges_left"]) for r in reports]
    assert states == [("DISCHARGED", 1), ("DISCHARGED", 0)]
    await _suppress(bus, clock, 20.0)
    assert _acks(bus)[-1] == ("FAILED", "agent_depleted")
    assert [result for result, _ in _acks(bus)] == ["DONE", "DONE", "FAILED"]


async def test_suppression_factory_priority_and_timeout() -> None:
    bus, clock, agent = await _suppression()
    authority = {"B1": SuppressionAuthority.FACTORY}
    topic = topics.FACTORY_EMERGENCY
    await _publish(bus, clock, topic, FactoryEmergency, 5.0, suppression_authority=authority)
    await _suppress(bus, clock, 6.0)
    assert _acks(bus)[-1] == ("REJECTED", "factory_priority")
    await _suppress(bus, clock, 7.0, src="factory")
    assert len(bus.messages(topics.ACT_ALL)) == 1
    clock.now = 12.0  # suppression.ack_timeout_s = 5 after t = 7
    await agent.on_tick(12.0)
    assert _acks(bus)[-1] == ("FAILED", "timeout")
    assert _payloads(bus, topics.EMERGENCY_SUPPRESSION)[-1]["suppression_state"] == "FAULT"
