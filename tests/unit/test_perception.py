from pathlib import Path
from typing import Any

import pytest

from firesafety.agents.perception.airflow import AirflowReaderAgent
from firesafety.agents.perception.energy import EnergyReaderAgent
from firesafety.agents.perception.filters import (
    EventCounter,
    SampleBuffer,
    in_range,
    median_value,
    median_vector,
    phase_asymmetry,
    slope_per_min,
)
from firesafety.agents.perception.gas import GasReaderAgent
from firesafety.agents.perception.temperature import TemperatureReaderAgent
from firesafety.agents.perception.workers import WorkerTrackerAgent
from firesafety.common import ids, topics
from firesafety.common.clock import SimClock
from firesafety.common.config import load_config
from firesafety.common.envelope import Envelope, make
from firesafety.common.messages import RawAirflow, RawEnergy, RawGas, RawTemperature, RawWorkers, RawZoneGas
from firesafety.common.mqtt import FakeBus

ROOT = Path(__file__).resolve().parents[2]
CONFIG = load_config(ROOT / "config")
RUN = "R"


# Filters


def test_sample_buffer_keeps_only_recent_samples() -> None:
    buffer = SampleBuffer[float](keep_s=10)
    for t in range(0, 30):
        buffer.add(float(t), float(t))
    assert buffer.recent(29, 3) == [(27.0, 27.0), (28.0, 28.0), (29.0, 29.0)]
    assert len(buffer.recent(29, 100)) == 11  # 19 .. 29
    assert buffer.last() == (29.0, 29.0)


def test_event_counter() -> None:
    counter = EventCounter(keep_s=60)
    for t in (1.0, 5.0, 20.0, 40.0):
        counter.add(t)
    assert counter.count(40, 30) == 2
    assert counter.count(40, 60) == 4


def test_median_value_and_staleness() -> None:
    buffer = SampleBuffer[float](keep_s=120)
    for t, v in [(1.0, 10.0), (1.5, 100.0), (2.0, 11.0), (2.5, 12.0)]:
        buffer.add(t, v)
    assert median_value(buffer, 3.0, 3.0, 5.0) == pytest.approx(11.5)
    assert median_value(buffer, 6.0, 3.0, 5.0) == 12.0  # no sample in 3 s, last one is 3.5 s old
    assert median_value(buffer, 8.0, 3.0, 5.0) is None  # last sample older than 5 s


def test_median_vector() -> None:
    buffer = SampleBuffer[list[float]](keep_s=120)
    buffer.add(1.0, [1.0, 10.0, 100.0])
    buffer.add(1.5, [3.0, 30.0, 300.0])
    buffer.add(2.0, [2.0, 20.0, 200.0])
    assert median_vector(buffer, 2.0, 3.0, 5.0) == [2.0, 20.0, 200.0]
    assert median_vector(buffer, 10.0, 3.0, 5.0) is None


def test_slope_per_min() -> None:
    samples = [(t / 2, 40.0 + 2.0 * (t / 2) / 60.0) for t in range(0, 121)]  # +2 degC/min over 60 s
    assert slope_per_min(samples, 20.0) == pytest.approx(2.0)
    assert slope_per_min(samples[:10], 20.0) is None  # spans only 4.5 s
    assert slope_per_min([], 20.0) is None


def test_phase_asymmetry_and_range() -> None:
    assert phase_asymmetry([41.6, 38.4, 40.0]) == pytest.approx(8.0)
    assert phase_asymmetry([0.1, 0.0, 0.2]) == 0.0
    plausible = CONFIG.rules.plausible_range
    assert in_range(plausible, "temperature", 45.0)
    assert not in_range(plausible, "temperature", 5000.0)
    assert in_range(plausible, "unknown", 1e9)


# Reader agents


async def _agent(agent_cls: type, *args: Any) -> tuple[FakeBus, SimClock, Any]:
    bus = FakeBus()
    clock = SimClock()
    clock.run_id = RUN
    agent = agent_cls(*args, bus, clock, CONFIG)
    await agent.start()
    return bus, clock, agent


async def _send(bus: FakeBus, block: str, node: str, model: type[Envelope], t: float, **values: Any) -> None:
    await bus.publish(topics.raw_node(block, node), make(model, src=node, sim_time=t, run_id=RUN, **values))


async def _tick(clock: SimClock, agent: Any, now: float) -> None:
    clock.now = now
    await agent.on_tick(now)


async def test_temperature_reader() -> None:
    bus, clock, agent = await _agent(TemperatureReaderAgent, "B1", "M1", ["T1", "T2", "T3"])
    for k in range(1, 7):
        t = k * 0.5
        await _send(bus, "B1", "B1.M1.T1", RawTemperature, t, value=40.0 + k)
        await _send(bus, "B1", "B1.M1.T3", RawTemperature, t, value=50.0)
    await _send(bus, "B1", "B1.M1.T3", RawTemperature, 3.0, value=5000.0)  # out of range
    await _tick(clock, agent, 3.0)
    ((topic, reading),) = bus.messages(topics.machine_reading("B1", "M1", "temperature"))
    assert reading["src"] == ids.reader_agent_id("temperature", "B1", "M1")
    assert reading["sensors"]["T1"]["value"] == pytest.approx(43.5)
    assert reading["sensors"]["T1"]["dT_dt"] is None  # less than 20 s of data
    assert reading["sensors"]["T2"]["value"] is None
    assert reading["sensors"]["T3"]["value"] == 50.0
    assert reading["sensors"]["T3"]["out_of_range_30s"] == 1


async def test_energy_reader() -> None:
    bus, clock, agent = await _agent(EnergyReaderAgent, "B1", "M3", "E1")
    sample = {"i": [44.0, 36.0, 40.0], "u": [400.0, 400.0, 400.0], "i_leak": 3.0, "duty_state": "overload"}
    for k in range(1, 7):
        await _send(bus, "B1", "B1.M3.E1", RawEnergy, k * 0.5, arc=(k == 5), **sample)
    await _tick(clock, agent, 3.0)
    await _tick(clock, agent, 5.0)
    await _tick(clock, agent, 20.0)
    first, later, stale = (p for _, p in bus.messages(topics.machine_reading("B1", "M3", "energy")))
    assert first["i_rms"] == [44.0, 36.0, 40.0]
    assert first["phase_asymmetry"] == pytest.approx(20.0)
    assert first["arc_flag"] is True  # arc at 2.5 s is within the 1 s latch
    assert first["duty_state"] == "overload"
    assert later["arc_flag"] is False
    assert later["i_leak"] == 3.0  # last sample is 2 s old
    assert stale["i_rms"] is None and stale["duty_state"] is None and stale["phase_asymmetry"] is None


async def test_machine_and_zone_gas_readers() -> None:
    bus, clock, machine = await _agent(GasReaderAgent, "B2", "R-12", ["G1"])
    await _send(bus, "B2", "B2.R-12.G1", RawGas, 1.0, co=2.0, co2=450.0, o3=10.0, h2=12.0, smoke=0.0)
    await _send(bus, "B2", "B2.R-12.G1", RawGas, 1.5, co=2.0, co2=450.0, o3=10.0, h2=99999.0, smoke=0.0)
    await _tick(clock, machine, 2.0)
    ((_, reading),) = bus.messages(topics.machine_reading("B2", "R-12", "gases"))
    assert reading["sensors"]["G1"]["h2"] == 12.0
    assert reading["sensors"]["G1"]["out_of_range_30s"] == 1

    bus, clock, zone = await _agent(GasReaderAgent, "B2", ids.ZONE, ["ZG1", "ZG2"])
    await _send(bus, "B2", "B2.zone.ZG2", RawZoneGas, 1.0, co=3.0, h2=6.0, smoke=0.1)
    await _tick(clock, zone, 2.0)
    ((_, reading),) = bus.messages(topics.zone_gases("B2"))
    assert reading["sensors"]["ZG2"] == {"co": 3.0, "h2": 6.0, "smoke": 0.1, "out_of_range_30s": 0}
    assert reading["sensors"]["ZG1"]["co"] is None


async def test_airflow_reader_and_worker_tracker() -> None:
    bus, clock, airflow = await _agent(AirflowReaderAgent, "B1", ["AF1", "AF2"])
    await _send(bus, "B1", "B1.zone.AF1", RawAirflow, 1.0, v_air=1.2, direction=90.0, hvac_mode="containment")
    await _tick(clock, airflow, 2.0)
    ((_, reading),) = bus.messages(topics.airflow("B1"))
    assert reading["sensors"]["AF1"]["v_air"] == 1.2
    assert reading["hvac_mode"] == "containment"

    bus, clock, tracker = await _agent(WorkerTrackerAgent, "B2")
    await _tick(clock, tracker, 1.0)
    assert bus.messages(topics.workers("B2")) == []
    counts = {"occupancy": 1, "at_assembly": 0, "man_down_ids": ["W-B2-1"]}
    raw = make(RawWorkers, src="simulator", sim_time=1.0, run_id=RUN, **counts)
    await bus.publish(topics.raw_workers("B2"), raw)
    await _tick(clock, tracker, 2.0)
    ((_, status),) = bus.messages(topics.workers("B2"))
    assert (status["occupancy"], status["man_down_ids"]) == (1, ["W-B2-1"])
