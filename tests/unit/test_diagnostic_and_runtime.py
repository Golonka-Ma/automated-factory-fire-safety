from pathlib import Path
from typing import Any

import pytest

from firesafety.agents.horizontal.diagnostic import (
    DiagnosticAgent,
    HealthInputs,
    NodeHealth,
    group_deviations,
)
from firesafety.common import topics
from firesafety.common.clock import SimClock
from firesafety.common.config import Settings, load_config
from firesafety.common.enums import ClockState, HealthVerdict
from firesafety.common.envelope import make
from firesafety.common.messages import Heartbeat, OperatorReset, SimClockMessage, TemperatureReading
from firesafety.common.mqtt import FakeBus, Payload
from firesafety.runtime.registry import Runtime, ScopedBus

ROOT = Path(__file__).resolve().parents[2]
CONFIG = load_config(ROOT / "config")
RULES = CONFIG.rules.diagnostics
SIGMA = RULES.sigma["temperature"]


def _health() -> NodeHealth:
    return NodeHealth("B1.M1.T1", RULES, SIGMA)


def _run(health: NodeHealth, times: range, **inputs: Any) -> HealthVerdict:
    """Update once per second at the given times with heartbeats always fresh."""
    verdict = health.verdict
    for t in times:
        verdict = health.update(float(t), HealthInputs(last_heartbeat=float(t), **inputs))
    return verdict


# NodeHealth state machine


def test_bad_link_degrades_and_recovers_after_hold() -> None:
    health = _health()
    assert _run(health, range(0, 5), rssi_dbm=-95.0) == HealthVerdict.DEGRADED
    assert _run(health, range(5, 64), rssi_dbm=-60.0) == HealthVerdict.DEGRADED
    assert _run(health, range(64, 66), rssi_dbm=-60.0) == HealthVerdict.TRUSTED


def test_drift_degrades_only_after_hold() -> None:
    health = _health()
    assert _run(health, range(0, 59), deviation=2.5) == HealthVerdict.TRUSTED
    assert _run(health, range(59, 61), deviation=2.5) == HealthVerdict.DEGRADED


def test_short_drift_does_not_degrade() -> None:
    health = _health()
    _run(health, range(0, 50), deviation=2.5)
    _run(health, range(50, 51), deviation=1.0)  # one dip resets the hold
    assert _run(health, range(51, 100), deviation=2.5) == HealthVerdict.TRUSTED


def test_large_deviation_quarantines_until_reset() -> None:
    health = _health()
    assert _run(health, range(0, 5), deviation=10.0) == HealthVerdict.TRUSTED
    assert _run(health, range(5, 6), deviation=10.0) == HealthVerdict.QUARANTINED
    assert _run(health, range(6, 200), deviation=0.1) == HealthVerdict.QUARANTINED
    health.reset()
    assert _run(health, range(200, 201), deviation=0.1) == HealthVerdict.TRUSTED


def test_out_of_range_samples_quarantine() -> None:
    health = _health()
    assert _run(health, range(0, 1), out_of_range_30s=2) == HealthVerdict.TRUSTED
    assert _run(health, range(1, 2), out_of_range_30s=3) == HealthVerdict.QUARANTINED


def test_missing_heartbeat_is_dead_and_recovers() -> None:
    health = _health()
    for t in range(0, 15):
        assert health.update(float(t), HealthInputs(last_heartbeat=0.0)) == HealthVerdict.TRUSTED
    assert health.update(15.0, HealthInputs(last_heartbeat=0.0)) == HealthVerdict.DEAD
    assert health.update(40.0, HealthInputs(last_heartbeat=35.0)) == HealthVerdict.DEAD
    assert health.update(45.0, HealthInputs(last_heartbeat=45.0)) == HealthVerdict.TRUSTED


def test_dead_has_priority_over_quarantine() -> None:
    health = _health()
    _run(health, range(0, 6), deviation=10.0)
    assert health.verdict == HealthVerdict.QUARANTINED
    assert health.update(30.0, HealthInputs(last_heartbeat=5.0)) == HealthVerdict.DEAD


def test_group_deviation_isolates_the_outlier() -> None:
    values: dict[str, float | None] = {"T1": 54.0, "T2": 47.6, "T3": 48.3}
    deviations = group_deviations(values, {"T1": True, "T2": True, "T3": True})
    assert deviations["T1"] == pytest.approx(54.0 - 48.3)
    assert deviations["T2"] == pytest.approx(0.7)
    assert deviations["T3"] == 0.0
    assert group_deviations(values, {"T1": False, "T2": True, "T3": True}) == {}


# DiagnosticAgent on a fake bus


async def test_diagnostic_agent_quarantines_with_substitute() -> None:
    bus = FakeBus()
    clock = SimClock()
    clock.run_id = "R"
    agent = DiagnosticAgent(bus, clock, CONFIG)
    await agent.start()
    nodes = [n.node_id for n in CONFIG.topology.nodes()]
    for t in range(0, 8):
        clock.now = float(t)
        for node in nodes:
            heartbeat = make(Heartbeat, src=node, sim_time=float(t), run_id="R", alive=True, uptime_s=t)
            await bus.publish(topics.health_heartbeat(node), heartbeat)
        sensors = {"T1": {"value": 120.0}, "T2": {"value": 47.6}, "T3": {"value": 48.4}}
        reading = make(TemperatureReading, src="reader", sim_time=float(t), run_id="R", sensors=sensors)
        await bus.publish(topics.machine_reading("B1", "M1", "temperature"), reading)
        await agent.on_tick(float(t))

    verdicts = [p for _, p in bus.messages(topics.health_verdict("B1.M1.T1"))]
    assert verdicts[0]["verdict"] == "TRUSTED"
    assert verdicts[-1]["verdict"] == "QUARANTINED"
    assert verdicts[-1]["substitute_value"] == pytest.approx(48.0)
    assert sorted(verdicts[-1]["substitute_sources"]) == ["B1.M1.T2", "B1.M1.T3"]
    assert verdicts[-1]["quality"] == 0.0
    # every node got a first verdict; unchanged verdicts are not repeated within 10 s
    assert len(bus.messages(topics.HEALTH_VERDICT_ALL)) == len(nodes) + 1

    reset = make(OperatorReset, src="operator", sim_time=8.0, run_id="R", target="B1.M1.T1")
    await bus.publish(topics.OPERATOR_RESET, reset)
    await agent.on_tick(8.0)
    assert bus.messages(topics.health_verdict("B1.M1.T1"))[-1][1]["verdict"] == "TRUSTED"


# ScopedBus and Runtime


async def test_scoped_bus_drops_old_handlers() -> None:
    bus = FakeBus()
    scoped = ScopedBus(bus)
    calls: list[str] = []

    async def old(topic: str, payload: Payload) -> None:
        calls.append("old")

    async def new(topic: str, payload: Payload) -> None:
        calls.append("new")

    await scoped.subscribe(topics.SIM_CLOCK, old)
    scoped.clear()
    await scoped.subscribe(topics.SIM_CLOCK, new)
    clock = make(SimClockMessage, src="simulator", sim_time=0.0, run_id="", state=ClockState.IDLE, speed=1.0)
    await scoped.publish(topics.SIM_CLOCK, clock)
    assert calls == ["new"]


async def test_runtime_rebuilds_agents_and_ticks_them() -> None:
    bus = FakeBus()
    runtime = Runtime(bus, CONFIG, Settings.from_env({}))
    await runtime.start()
    first_agents = runtime.agents
    # 5 machines x 3 readers + 2 blocks x 3 readers + diagnostic + 5 machine + 2 zone agents
    # + factory, fire support, suppression and evacuation agents
    assert len(first_agents) == 33

    def clock(run_id: str, t: float) -> SimClockMessage:
        fields = {"state": ClockState.RUNNING, "speed": 1.0}
        return make(SimClockMessage, src="simulator", sim_time=t, run_id=run_id, **fields)

    await bus.publish(topics.SIM_CLOCK, clock("R1", 0.0))
    assert runtime.agents is not first_agents
    assert runtime.clock.run_id == "R1"
    readings = bus.messages(topics.machine_reading("B1", "SZ-07", "temperature"))
    assert len(readings) == 1 and readings[0][1]["run_id"] == "R1"
    second_agents = runtime.agents
    await bus.publish(topics.SIM_CLOCK, clock("R1", 1.0))
    assert runtime.agents is second_agents
    assert len(bus.messages(topics.machine_reading("B1", "SZ-07", "temperature"))) == 2
