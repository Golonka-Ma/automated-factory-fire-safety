"""Evacuation Agent (PLAN §5.7): turns the factory emergency state into `emergency/evacuation` reports.


While `factory/emergency.evacuation_mode` is not `none`, a report is published on every clock tick (1 Hz)
and whenever the evacuated blocks change. The simulator moves workers out of the listed blocks.
"""

import logging

from pydantic import ValidationError

from firesafety.agents.base import BaseAgent
from firesafety.common import ids, topics
from firesafety.common.clock import SimClock
from firesafety.common.config import AppConfig
from firesafety.common.enums import EvacuationMode, RiskLevel, at_least
from firesafety.common.messages import EvacuationReport, FactoryEmergency, WorkersStatus, ZoneStatus
from firesafety.common.mqtt import Bus, Payload

log = logging.getLogger(__name__)


class EvacuationAgent(BaseAgent):
    def __init__(self, bus: Bus, clock: SimClock, config: AppConfig) -> None:
        super().__init__(ids.EVACUATION, bus, clock, config)
        topo = config.topology
        self._block_ids = sorted(topo.blocks)
        self._default_occupancy = {b: topo.blocks[b].occupancy for b in self._block_ids}
        self.mode = EvacuationMode.NONE
        self.blocks: list[str] = []
        self._counted: dict[str, int] = {}
        self._workers: dict[str, WorkersStatus] = {}
        self._zone_risk: dict[str, RiskLevel] = {}

    async def setup(self) -> None:
        await self.subscribe(topics.FACTORY_EMERGENCY, self._on_emergency)
        await self.subscribe(topics.WORKERS_ALL, self._on_workers)
        await self.subscribe(topics.BLOCK_STATUS_ALL, self._on_zone_status)

    async def _on_emergency(self, topic: str, payload: Payload) -> None:
        try:
            emergency = FactoryEmergency.model_validate(payload)
        except ValidationError:
            return
        mode = emergency.evacuation_mode
        if mode == EvacuationMode.NONE:
            blocks: list[str] = []
            self._counted = {}
        elif mode == EvacuationMode.FULL:
            blocks = list(self._block_ids)
        else:
            blocks = [b for b in self._block_ids if b in emergency.evacuate_blocks]
        for b in blocks:
            # persons to evacuate: occupancy of each block at the moment it was added
            self._counted.setdefault(b, self._occupancy(b))
        changed = (mode, blocks) != (self.mode, self.blocks)
        self.mode, self.blocks = mode, blocks
        if changed and mode != EvacuationMode.NONE:
            await self._publish()

    async def _on_workers(self, topic: str, payload: Payload) -> None:
        try:
            self._workers[topics.parse(topic).block or ""] = WorkersStatus.model_validate(payload)
        except ValidationError:
            return

    async def _on_zone_status(self, topic: str, payload: Payload) -> None:
        try:
            status = ZoneStatus.model_validate(payload)
        except ValidationError:
            return
        self._zone_risk[topics.parse(topic).block or ""] = status.zone_risk

    def _occupancy(self, block: str) -> int:
        workers = self._workers.get(block)
        return workers.occupancy if workers is not None else self._default_occupancy[block]

    def report(self) -> dict[str, object]:
        """Fields of the current `emergency/evacuation` report."""
        man_down = {w for b in self.blocks if b in self._workers for w in self._workers[b].man_down_ids}
        risk = self._zone_risk
        return {
            "evacuation_mode": self.mode,
            "blocks": list(self.blocks),
            "avoid_blocks": [
                b for b in self._block_ids if at_least(risk.get(b, RiskLevel.NORMAL), RiskLevel.WARNING)
            ],
            "persons_to_evacuate": sum(self._counted.values()),
            "persons_safe": sum(w.at_assembly for w in self._workers.values()),
            "man_down_ids": sorted(man_down),
        }

    async def _publish(self) -> None:
        await self.publish(topics.EMERGENCY_EVACUATION, EvacuationReport, **self.report())

    async def on_tick(self, now: float) -> None:
        if self.mode != EvacuationMode.NONE:
            await self._publish()
