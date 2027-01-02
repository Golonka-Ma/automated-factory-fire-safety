import json
from pathlib import Path
from typing import Any

import pytest

from firesafety.common import topics
from firesafety.common.config import load_config
from firesafety.common.enums import (
    AuthorityLevel,
    ClockState,
    FaultType,
    ReadyComponent,
    RequestState,
    SimAction,
)
from firesafety.common.envelope import make
from firesafety.common.messages import Command, FaultSpec, OperatorRequest, SimControl, SimReady
from firesafety.common.mqtt import FakeBus
from firesafety.sim.engine import Simulator

ROOT = Path(__file__).resolve().parents[2]
CONFIG = load_config(ROOT / "config")
SCENARIOS = ROOT / "scenarios"


async def _simulator(scenarios_dir: Path = SCENARIOS) -> tuple[FakeBus, Simulator]:
    bus = FakeBus()
    sim = Simulator(bus, CONFIG, scenarios_dir, speed=10.0)
    await sim.setup()
    return bus, sim


def _without_ids(payload: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in payload.items() if k not in ("msg_id", "ts")}


async def _raw_after_steps(seed: int, steps: int) -> list[tuple[str, dict[str, Any]]]:
    bus, sim = await _simulator()
    sim.load("S1", seed=seed, run_id="R")
    await sim.start()
    for _ in range(steps):
        await sim.step()
    return [(t, _without_ids(p)) for t, p in bus.messages(topics.RAW_ALL)]


async def test_same_seed_gives_identical_samples_and_other_seed_differs() -> None:
    first = await _raw_after_steps(seed=7, steps=40)
    second = await _raw_after_steps(seed=7, steps=40)
    other = await _raw_after_steps(seed=8, steps=40)
    assert first == second
    assert first != other


async def test_publication_rates() -> None:
    bus, sim = await _simulator()
    sim.load("S1", run_id="R")
    await sim.start()  # publishes the tick of t = 0
    for _ in range(10):  # 10 steps of 0.5 s = 5 s
        await sim.step()
    assert len(bus.messages(topics.raw_node("B1", "B1.SZ-07.T1"))) == 11  # 2 Hz, t = 0 .. 5
    assert len(bus.messages(topics.SIM_CLOCK)) == 6  # 1 Hz
    assert len(bus.messages(topics.raw_workers("B1"))) == 6
    assert len(bus.messages(topics.health_heartbeat("B1.SZ-07.T1"))) == 2  # every 5 s
    assert len(bus.messages(topics.health_link("B2.zone.AF2"))) == 2
    assert all(p["run_id"] == "R" for _, p in bus.messages())


async def test_lifecycle_events_operator_and_dead_node(tmp_path: Path) -> None:
    scenario = {
        "scenario_id": "T",
        "name": "tiny",
        "duration_s": 3,
        "events": [{"t": 1, "target": "B1.SZ-07", "set": {"arc": True}}],
        "operator": [{"t": 2, "action": "veto"}],
        "faults": [{"t": 0, "node": "B1.SZ-07.T2", "type": "dead"}],
    }
    (tmp_path / "t.json").write_text(json.dumps(scenario), encoding="utf-8")
    bus, sim = await _simulator(tmp_path)
    sim.load("T", run_id="R1")
    await sim.start()
    for _ in range(100):
        if not sim.running:
            break
        await sim.step()
    assert sim.state == ClockState.FINISHED

    clocks = [p for _, p in bus.messages(topics.SIM_CLOCK)]
    assert (clocks[0]["state"], clocks[0]["sim_time"]) == ("running", 0.0)
    assert (clocks[-1]["state"], clocks[-1]["sim_time"]) == ("finished", 3.0)
    truth = [(p["event"], p["sim_time"]) for _, p in bus.messages(topics.SIM_TRUTH)]
    assert truth[0] == ("scenario_start", 0.0)
    assert ("fault", 0.0) in truth
    assert ("scenario_event", 1.0) in truth
    assert ("operator", 2.0) in truth
    assert truth[-1] == ("scenario_end", 3.0)
    vetoes = bus.messages(topics.OPERATOR_VETO)
    assert len(vetoes) == 1 and vetoes[0][1]["src"] == "operator"

    assert bus.messages(topics.raw_node("B1", "B1.SZ-07.T2")) == []
    assert bus.messages(topics.health_heartbeat("B1.SZ-07.T2")) == []
    energy = [p for _, p in bus.messages(topics.raw_node("B1", "B1.SZ-07.E1"))]
    assert energy[0]["arc"] is False and energy[-1]["arc"] is True


async def test_operator_reacts_to_the_a4_request(tmp_path: Path) -> None:
    scenario = {
        "scenario_id": "T",
        "name": "veto",
        "duration_s": 10,
        "operator": [{"after_request_s": 2, "action": "veto"}],
    }
    (tmp_path / "t.json").write_text(json.dumps(scenario), encoding="utf-8")
    bus, sim = await _simulator(tmp_path)
    sim.load("T", run_id="R1")
    await sim.start()
    for _ in range(6):  # t = 3.0
        await sim.step()
    request = make(
        OperatorRequest,
        src="factory",
        sim_time=3.0,
        run_id="R1",
        request_id="A4-1",
        reason="test",
        deadline_sim_time=33.0,
        state=RequestState.PENDING,
    )
    await bus.publish(topics.FACTORY_OPERATOR_REQUEST, request)
    await bus.publish(topics.FACTORY_OPERATOR_REQUEST, request)  # republished: scheduled once
    while sim.running:
        await sim.step()
    truth = [p["sim_time"] for _, p in bus.messages(topics.SIM_TRUTH) if p["event"] == "operator"]
    assert truth == [5.0]
    assert len(bus.messages(topics.OPERATOR_VETO)) == 1


async def test_wait_ready() -> None:
    bus, sim = await _simulator()
    sim.load("S1", run_id="R2")
    with pytest.raises(TimeoutError):
        await sim.wait_ready({"recorder"}, timeout_s=0.1)
    ready = make(SimReady, src="recorder", sim_time=0.0, run_id="R2", component=ReadyComponent.RECORDER)
    await bus.publish(topics.SIM_READY, ready)
    await sim.wait_ready({"recorder"}, timeout_s=0.1)


async def test_commands_are_acknowledged_after_the_plc_delay() -> None:
    bus, sim = await _simulator()
    sim.load("S1", run_id="R3")
    await sim.start()
    command = make(
        Command,
        src="zone.B1",
        sim_time=0.0,
        run_id="R3",
        authority_level=AuthorityLevel.A2,
        params={"percent": 70},
        reason="test",
    )
    await bus.publish(topics.cmd_machine("B1", "SZ-07", "derate"), command)
    assert bus.messages(topics.ACK_ALL) == []
    await sim.step()  # t = 0.5 = submit time + plc_delay_s
    ((topic, ack),) = bus.messages(topics.ACK_ALL)
    assert topic == "ack/cmd/block/B1/machine/SZ-07/derate"
    assert (ack["result"], ack["cmd_msg_id"]) == ("DONE", command.msg_id)
    assert sim.run is not None and sim.run.model.electrical["B1.SZ-07"].derate_percent == 70


async def test_sim_control_load_speed_fault_and_stop() -> None:
    bus, sim = await _simulator()

    async def control(**fields: Any) -> None:
        message = make(SimControl, src="bench", sim_time=0.0, run_id="", **fields)
        await bus.publish(topics.SIM_CONTROL, message)

    await control(action=SimAction.LOAD, scenario_id="S1", seed=3, speed=5.0, load_run_id="R4")
    assert sim.run is not None and sim.run.run_id == "R4" and sim.run.seed == 3
    assert sim.speed == 5.0
    await control(action=SimAction.SET_SPEED, speed=2.0)
    assert sim.speed == 2.0

    await sim.start()
    await sim.step()
    fault = FaultSpec(node="B1.SZ-07.T3", type=FaultType.DEAD)
    await control(action=SimAction.INJECT_FAULT, fault=fault)
    assert sim.run.faults.is_dead("B1.SZ-07.T3", sim.run.now)
    before = len(bus.messages(topics.raw_node("B1", "B1.SZ-07.T3")))
    await sim.step()
    assert len(bus.messages(topics.raw_node("B1", "B1.SZ-07.T3"))) == before

    await control(action=SimAction.STOP)
    assert sim.state == ClockState.FINISHED
    assert bus.messages(topics.SIM_CLOCK)[-1][1]["state"] == "finished"
