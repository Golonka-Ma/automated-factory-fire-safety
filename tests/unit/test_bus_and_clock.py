import pytest
from pydantic import ValidationError


from firesafety.common import topics
from firesafety.common.clock import SimClock
from firesafety.common.enums import ClockState, ReadyComponent, RiskLevel, SystemState
from firesafety.common.envelope import make
from firesafety.common.messages import SimClockMessage, SimReady, ZoneStatus
from firesafety.common.mqtt import FakeBus, Payload, RecentIds


def _zone_status() -> ZoneStatus:
    return make(
        ZoneStatus,
        src="zone.B1",
        sim_time=1.0,
        run_id="run",
        system_state=SystemState.OBSERVATION,
        state_since=0.0,
        zone_risk=RiskLevel.NORMAL,
    )


def _clock(run_id: str, state: ClockState, sim_time: float) -> SimClockMessage:
    return make(
        SimClockMessage,
        src="simulator",
        sim_time=sim_time,
        run_id=run_id,
        scenario_id="S1" if run_id else "",
        state=state,
        speed=10.0,
    )


async def test_fake_bus_dispatches_by_pattern() -> None:
    bus = FakeBus()
    received: list[tuple[str, str]] = []

    async def zone_handler(topic: str, payload: Payload) -> None:
        received.append(("zone", topic))

    async def all_handler(topic: str, payload: Payload) -> None:
        received.append(("all", topic))

    await bus.subscribe(topics.BLOCK_STATUS_ALL, zone_handler)
    await bus.subscribe(topics.ALL, all_handler)
    await bus.publish(topics.block_status("B1"), _zone_status())
    ready = make(SimReady, src="runtime", sim_time=0, run_id="", component="runtime")
    await bus.publish(topics.SIM_READY, ready)

    assert received == [("zone", "block/B1/status"), ("all", "block/B1/status"), ("all", "sim/ready")]
    assert len(bus.messages(topics.BLOCK_STATUS_ALL)) == 1
    assert bus.messages()[1][1]["component"] == ReadyComponent.RUNTIME


async def test_fake_bus_rejects_wrong_model_and_unknown_topic() -> None:
    bus = FakeBus()
    ready = make(SimReady, src="runtime", sim_time=0, run_id="", component=ReadyComponent.RUNTIME)
    with pytest.raises(ValidationError):
        await bus.publish(topics.block_status("B1"), ready)
    with pytest.raises(ValueError):
        await bus.publish("foo/bar", ready)
    assert bus.published == []


async def test_fake_bus_propagates_handler_errors() -> None:
    bus = FakeBus()

    async def broken(topic: str, payload: Payload) -> None:
        raise RuntimeError("boom")

    await bus.subscribe(topics.ALL, broken)
    with pytest.raises(RuntimeError):
        await bus.publish(topics.block_status("B1"), _zone_status())


async def test_clock_tracks_runs_and_ticks() -> None:
    bus = FakeBus()
    clock = SimClock()
    await clock.attach(bus)
    runs: list[str] = []
    ticks: list[float] = []

    async def on_new_run(run_id: str) -> None:
        runs.append(run_id)

    async def on_tick(now: float) -> None:
        ticks.append(now)

    clock.on_new_run(on_new_run)
    clock.on_tick(on_tick)

    await bus.publish(topics.SIM_CLOCK, _clock("", ClockState.IDLE, 0.0))
    assert (runs, ticks, clock.running) == ([], [], False)

    await bus.publish(topics.SIM_CLOCK, _clock("R1", ClockState.RUNNING, 1.0))
    await bus.publish(topics.SIM_CLOCK, _clock("R1", ClockState.RUNNING, 2.0))
    assert clock.running
    assert (clock.run_id, clock.scenario_id, clock.now, clock.speed) == ("R1", "S1", 2.0, 10.0)

    await bus.publish(topics.SIM_CLOCK, _clock("R1", ClockState.FINISHED, 3.0))
    await bus.publish(topics.SIM_CLOCK, _clock("", ClockState.IDLE, 0.0))

    assert runs == ["R1", ""]
    assert ticks == [1.0, 2.0]
    assert clock.state == ClockState.IDLE


def test_recent_ids_drops_duplicates_and_forgets_old_ids() -> None:
    recent = RecentIds(maxlen=2)
    assert recent.seen_before("a") is False
    assert recent.seen_before("a") is True
    assert recent.seen_before("b") is False
    assert recent.seen_before("c") is False  # "a" is forgotten (maxlen 2)
    assert recent.seen_before("a") is False
    assert recent.seen_before("c") is True
