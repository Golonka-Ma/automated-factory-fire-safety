"""Worker tracker of a block: passes the latest occupancy, assembly count and man-down list through."""

import logging

from pydantic import ValidationError

from firesafety.agents.base import BaseAgent
from firesafety.common import ids, topics
from firesafety.common.clock import SimClock
from firesafety.common.config import AppConfig
from firesafety.common.messages import RawWorkers, WorkersStatus
from firesafety.common.mqtt import Bus, Payload

log = logging.getLogger(__name__)


class WorkerTrackerAgent(BaseAgent):
    def __init__(self, block: str, bus: Bus, clock: SimClock, config: AppConfig) -> None:
        super().__init__(ids.reader_agent_id("workers", block, ids.ZONE), bus, clock, config)
        self.block = block
        self._latest: RawWorkers | None = None

    async def setup(self) -> None:
        await self.subscribe(topics.raw_workers(self.block), self._on_raw)

    async def _on_raw(self, topic: str, payload: Payload) -> None:
        try:
            self._latest = RawWorkers.model_validate(payload)
        except ValidationError:
            log.debug("invalid workers message on %s", topic)

    async def on_tick(self, now: float) -> None:
        latest = self._latest
        if latest is None or now - latest.sim_time > self.config.rules.readers.stale_after_s:
            return
        await self.publish(
            topics.workers(self.block),
            WorkersStatus,
            occupancy=latest.occupancy,
            at_assembly=latest.at_assembly,
            man_down_ids=list(latest.man_down_ids),
        )
