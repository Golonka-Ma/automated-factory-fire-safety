"""Gas reader for a machine (`G1`) or a zone (`ZG1`, `ZG2`): per-field medians (PLAN §5.1)."""

import logging

from pydantic import ValidationError

from firesafety.agents.base import BaseAgent
from firesafety.agents.perception.filters import EventCounter, SampleBuffer, in_range, median_value
from firesafety.common import ids, topics
from firesafety.common.clock import SimClock
from firesafety.common.config import AppConfig
from firesafety.common.messages import (
    GasReading,
    GasSensorReading,
    RawGas,
    RawZoneGas,
    ZoneGasReading,
    ZoneGasSensorReading,
)
from firesafety.common.mqtt import Bus, Payload

log = logging.getLogger(__name__)


MACHINE_FIELDS = ("co", "co2", "o3", "h2", "smoke")
ZONE_FIELDS = ("co", "h2", "smoke")


class GasReaderAgent(BaseAgent):
    """`owner` is a machine id, or `ids.ZONE` for the zone sensors of the block."""

    def __init__(
        self, block: str, owner: str, sensors: list[str], bus: Bus, clock: SimClock, config: AppConfig
    ) -> None:
        super().__init__(ids.reader_agent_id("gas", block, owner), bus, clock, config)
        self.block = block
        self.owner = owner
        self.zone = owner == ids.ZONE
        self.fields = ZONE_FIELDS if self.zone else MACHINE_FIELDS
        keep = config.rules.readers.buffer_s
        self._buffers = {s: {f: SampleBuffer[float](keep) for f in self.fields} for s in sensors}
        self._rejected = {s: EventCounter(keep) for s in sensors}

    async def setup(self) -> None:
        for sensor in self._buffers:
            node = ids.node_id(self.block, self.owner, sensor)
            await self.subscribe(topics.raw_node(self.block, node), self._on_raw)

    async def _on_raw(self, topic: str, payload: Payload) -> None:
        try:
            sample = (RawZoneGas if self.zone else RawGas).model_validate(payload)
        except ValidationError:
            log.debug("invalid raw sample on %s", topic)
            return
        sensor = ids.parse_node_id(sample.src)[2]
        if sensor not in self._buffers:
            return
        plausible = self.config.rules.plausible_range
        values = {f: float(getattr(sample, f)) for f in self.fields}
        if not all(in_range(plausible, f, v) for f, v in values.items()):
            self._rejected[sensor].add(sample.sim_time)
            return
        for field_name, value in values.items():
            self._buffers[sensor][field_name].add(sample.sim_time, value)

    async def on_tick(self, now: float) -> None:
        r = self.config.rules.readers
        reading_cls = ZoneGasSensorReading if self.zone else GasSensorReading
        sensors = {
            sensor: reading_cls(
                **{f: median_value(b, now, r.median_window_s, r.stale_after_s) for f, b in buffers.items()},
                out_of_range_30s=self._rejected[sensor].count(now, r.out_of_range_window_s),
            )
            for sensor, buffers in self._buffers.items()
        }
        if self.zone:
            await self.publish(topics.zone_gases(self.block), ZoneGasReading, sensors=sensors)
        else:
            topic = topics.machine_reading(self.block, self.owner, "gases")
            await self.publish(topic, GasReading, sensors=sensors)
