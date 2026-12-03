"""Agent registry and run-scoped rebuild of the runtime (PLAN §2.2, §2.4).


All agents of a run subscribe through a `ScopedBus`. When `sim/clock` shows a new `run_id`, the runtime
drops every subscription of the old agents at once and builds a fresh set from the topology, so no state
(memory, timers, incidents, verdicts) survives from one run to the next.
"""

import logging

from pydantic import BaseModel

from firesafety.agents.base import BaseAgent
from firesafety.agents.horizontal.diagnostic import DiagnosticAgent
from firesafety.agents.perception.airflow import AirflowReaderAgent
from firesafety.agents.perception.energy import EnergyReaderAgent
from firesafety.agents.perception.gas import GasReaderAgent
from firesafety.agents.perception.temperature import TemperatureReaderAgent
from firesafety.agents.perception.workers import WorkerTrackerAgent
from firesafety.common import ids
from firesafety.common.clock import SimClock
from firesafety.common.config import AppConfig, Settings
from firesafety.common.mqtt import Bus, Handler, Payload

log = logging.getLogger(__name__)


class ScopedBus:
    """Bus view whose subscriptions can all be dropped with `clear()`.


    Each pattern is subscribed on the underlying bus once; a forwarder passes messages to the handlers
    currently registered for that pattern.
    """

    def __init__(self, bus: Bus) -> None:
        self._bus = bus
        self._handlers: dict[str, list[Handler]] = {}

    async def subscribe(self, pattern: str, handler: Handler) -> None:
        if pattern not in self._handlers:
            self._handlers[pattern] = []

            async def forward(topic: str, payload: Payload, pattern: str = pattern) -> None:
                for registered in list(self._handlers.get(pattern, [])):
                    await registered(topic, payload)

            await self._bus.subscribe(pattern, forward)
        self._handlers[pattern].append(handler)

    async def publish(self, topic: str, message: BaseModel) -> None:
        await self._bus.publish(topic, message)

    def clear(self) -> None:
        for handlers in self._handlers.values():
            handlers.clear()


def build_agents(bus: Bus, clock: SimClock, config: AppConfig, settings: Settings) -> list[BaseAgent]:
    """All agents of the implemented layers, from the topology."""
    topo = config.topology
    sensors = topo.machine_sensors
    agents: list[BaseAgent] = []
    for ref in topo.machines():
        temperature_sensors = list(sensors.temperature)
        agents.append(TemperatureReaderAgent(ref.block, ref.machine, temperature_sensors, bus, clock, config))
        if sensors.energy:
            agents.append(EnergyReaderAgent(ref.block, ref.machine, sensors.energy[0], bus, clock, config))
        agents.append(GasReaderAgent(ref.block, ref.machine, list(sensors.gas), bus, clock, config))
    for block_id, block in topo.blocks.items():
        zone = block.zone_sensors
        agents.append(GasReaderAgent(block_id, ids.ZONE, list(zone.zone_gas), bus, clock, config))
        agents.append(AirflowReaderAgent(block_id, list(zone.airflow), bus, clock, config))
        agents.append(WorkerTrackerAgent(block_id, bus, clock, config))
    agents.append(DiagnosticAgent(bus, clock, config))
    return agents


class Runtime:
    """Owns the clock, the scoped bus and the current set of agents."""

    def __init__(self, bus: Bus, config: AppConfig, settings: Settings) -> None:
        self.bus = bus
        self.config = config
        self.settings = settings
        self.clock = SimClock()
        self.scoped = ScopedBus(bus)
        self.agents: list[BaseAgent] = []

    async def start(self) -> None:
        await self.clock.attach(self.bus)
        self.clock.on_new_run(self._rebuild)
        self.clock.on_tick(self._tick)
        await self._rebuild(self.clock.run_id)

    async def _rebuild(self, run_id: str) -> None:
        self.scoped.clear()
        self.agents = build_agents(self.scoped, self.clock, self.config, self.settings)
        for agent in self.agents:
            await agent.start()
        log.info("built %d agents for run %r", len(self.agents), run_id)

    async def _tick(self, now: float) -> None:
        for agent in list(self.agents):
            await agent.on_tick(now)
