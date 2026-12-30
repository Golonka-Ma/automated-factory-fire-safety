"""Base class of all agents (PLAN §2.2, §2.3)."""

from typing import Any

from firesafety.common.clock import SimClock
from firesafety.common.config import AppConfig
from firesafety.common.envelope import Envelope, make
from firesafety.common.mqtt import Bus, Handler


class BaseAgent:
    """An agent of the runtime.


    * `start()` subscribes to the agent's topics (override `setup()`).
    * `publish()` fills the envelope: `src = agent_id`, `sim_time = clock.now`, `run_id = clock.run_id`.
    * `on_tick(now)` is called by the runtime on every `sim/clock` message while a run is running.
    """

    def __init__(self, agent_id: str, bus: Bus, clock: SimClock, config: AppConfig) -> None:
        self.agent_id = agent_id
        self.bus = bus
        self.clock = clock
        self.config = config

    async def start(self) -> None:
        await self.setup()

    async def setup(self) -> None:
        """Subscribe to the agent's topics."""

    async def subscribe(self, pattern: str, handler: Handler) -> None:
        await self.bus.subscribe(pattern, handler)

    async def publish(self, topic: str, model: type[Envelope], **fields: Any) -> None:
        message = make(model, src=self.agent_id, sim_time=self.clock.now, run_id=self.clock.run_id, **fields)
        await self.bus.publish(topic, message)

    async def on_tick(self, now: float) -> None:
        """Called once per simulated second while a run is running."""

    async def stop(self) -> None:
        """Called before the agent is discarded (new run, shutdown); cancels background work."""
