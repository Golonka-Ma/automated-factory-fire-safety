"""Background decisions of slow (LangGraph) deciders (D39): the shells keep receiving messages."""

import asyncio
from pathlib import Path

from firesafety.agents.decision.contracts import (
    DecisionResult,
    MachineContext,
    MachineProposal,
    ZoneContext,
    ZoneProposal,
)
from firesafety.agents.decision.deterministic.machine import decide_machine
from firesafety.agents.decision.deterministic.zone import decide_zone
from firesafety.agents.decision.machine import MachineAgent
from firesafety.agents.decision.shell import DecisionAgent
from firesafety.agents.decision.zone import ZoneAgent
from firesafety.agents.memory import MemoryView
from firesafety.common import topics
from firesafety.common.clock import SimClock
from firesafety.common.config import load_config
from firesafety.common.enums import DecisionEngine, IsolationState, RiskLevel, SystemState
from firesafety.common.envelope import make
from firesafety.common.messages import GasReading, MachineFeatures, MachineStatus, OperatorReset
from firesafety.common.mqtt import FakeBus, Payload

CONFIG = load_config(Path(__file__).resolve().parents[2] / "config")
RUN = "R"


class GatedZoneDecider:
    """Deterministic zone decisions that wait until the test opens the gate (a stand-in for a slow LLM)."""

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.gate.set()
        self.contexts: list[ZoneContext] = []

    async def decide(self, ctx: ZoneContext, mem: MemoryView) -> DecisionResult[ZoneProposal]:
        self.contexts.append(ctx)
        await self.gate.wait()
        return DecisionResult(decide_zone(ctx))


async def _zone() -> tuple[FakeBus, SimClock, ZoneAgent, GatedZoneDecider]:
    clock = SimClock()
    clock.run_id = RUN
    bus = FakeBus()
    decider = GatedZoneDecider()
    zone = ZoneAgent("B1", decider, bus, clock, CONFIG, DecisionEngine.LANGGRAPH)
    await zone.start()
    return bus, clock, zone, decider


async def _warning(bus: FakeBus, clock: SimClock, t: float) -> None:
    """Status of SZ-07 at WARNING, as its Machine Agent would publish it."""
    clock.now = t
    status = make(
        MachineStatus,
        src="test",
        sim_time=t,
        run_id=RUN,
        risk_level=RiskLevel.WARNING,
        reason="test",
        risk_score=60,
        level_since=t,
        machine_sources=[],
        features=MachineFeatures(),
        isolation_state=IsolationState.ENERGIZED,
        discharges_left=2,
    )
    await bus.publish(topics.machine_status("B1", "SZ-07"), status)


async def _settle(agent: DecisionAgent) -> None:
    """Let the background decision (and the decisions it coalesced) finish."""
    for _ in range(200):
        task = agent._task
        if task is None or task.done():
            return
        await asyncio.sleep(0)
    raise AssertionError("the background decision did not finish")


def _commands(bus: FakeBus) -> list[Payload]:
    return [payload for _, payload in bus.messages(topics.CMD_ALL)]


async def test_slow_decision_does_not_block_and_coalesces_triggers() -> None:
    bus, clock, zone, decider = await _zone()
    decider.gate.clear()
    await _warning(bus, clock, 90.0)  # returns although the decision is still running
    await _warning(bus, clock, 91.0)
    await _warning(bus, clock, 92.0)
    await asyncio.sleep(0)
    assert zone.state == SystemState.OBSERVATION
    assert len(decider.contexts) == 1  # the later triggers wait as one coalesced trigger

    clock.now = 93.0
    decider.gate.set()
    await _settle(zone)
    assert zone.state == SystemState.PREVENTION
    assert zone.state_since == 93.0  # applied when the decision returned, not when it was triggered
    assert len(decider.contexts) == 2  # the first decision plus one for the coalesced triggers
    assert [c["incident_id"] for c in _commands(bus)] == ["INC-B1-1"]  # one derate, not repeated


async def test_stale_proposal_is_dropped_and_decided_again() -> None:
    bus, clock, zone, decider = await _zone()
    await _warning(bus, clock, 90.0)
    await _settle(zone)
    assert (zone.state, zone.incident_id) == (SystemState.PREVENTION, "INC-B1-1")

    decider.gate.clear()
    await _warning(bus, clock, 95.0)
    await asyncio.sleep(0)  # the decision starts with the PREVENTION context of INC-B1-1 and waits
    clock.now = 96.0
    reset = make(OperatorReset, src="test", sim_time=96.0, run_id=RUN, target="B1")
    await bus.publish(topics.OPERATOR_RESET, reset)
    assert (zone.state, zone.incident_id) == (SystemState.OBSERVATION, None)

    decider.gate.set()
    await _settle(zone)
    assert len(decider.contexts) == 3  # the stale proposal was dropped and the zone decided again
    assert decider.contexts[2].system_state == SystemState.OBSERVATION
    assert [c["incident_id"] for c in _commands(bus)] == ["INC-B1-1", "INC-B1-2"]


async def test_stop_cancels_a_running_decision() -> None:
    bus, clock, zone, decider = await _zone()
    decider.gate.clear()
    await _warning(bus, clock, 90.0)
    await asyncio.sleep(0)
    await zone.stop()
    decider.gate.set()
    await _warning(bus, clock, 91.0)  # ignored after stop
    await asyncio.sleep(0)
    assert zone.state == SystemState.OBSERVATION
    assert _commands(bus) == []
    assert len(decider.contexts) == 1


class GatedMachineDecider:
    """Deterministic machine decisions that wait until the test opens the gate."""

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.gate.set()

    async def decide(self, ctx: MachineContext, mem: MemoryView) -> DecisionResult[MachineProposal]:
        await self.gate.wait()
        return DecisionResult(decide_machine(ctx))


async def test_machine_level_is_applied_when_the_slow_decision_returns() -> None:
    clock = SimClock()
    clock.run_id = RUN
    bus = FakeBus()
    decider = GatedMachineDecider()
    ref = CONFIG.topology.machine("B1", "SZ-07")
    machine = MachineAgent(ref, decider, bus, clock, CONFIG, DecisionEngine.LANGGRAPH)
    await machine.start()
    decider.gate.clear()
    clock.now = 10.0
    sensors = {"G1": {"co": 16.0, "co2": 450.0, "o3": 130.0, "h2": 0.0, "smoke": 0.0}}
    reading = make(GasReading, src="test", sim_time=10.0, run_id=RUN, sensors=sensors)
    await bus.publish(topics.machine_reading("B1", "SZ-07", "gases"), reading)
    await asyncio.sleep(0)
    assert machine.level == RiskLevel.NORMAL  # the decision is still running

    clock.now = 12.0
    decider.gate.set()
    await _settle(machine)
    assert (machine.level, machine.level_since) == (RiskLevel.WARNING, 12.0)
