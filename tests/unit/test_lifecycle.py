"""Run lifecycle of bench-mode components (runtime, recorder)."""

import asyncio

from firesafety.common import topics
from firesafety.common.clock import SimClock
from firesafety.common.enums import ReadyComponent
from firesafety.common.lifecycle import RunLifecycle
from firesafety.common.mqtt import FakeBus


async def test_bench_component_gives_up_when_its_run_never_starts() -> None:
    bus = FakeBus()
    lifecycle = RunLifecycle(bus, SimClock(), ReadyComponent.RUNTIME, "R1", start_timeout_s=0.5)
    await asyncio.wait_for(lifecycle.run_until_done(), timeout=5.0)
    ready = [payload for _, payload in bus.messages(topics.SIM_READY)]
    assert ready and all(p["run_id"] == "R1" and p["component"] == "runtime" for p in ready)
