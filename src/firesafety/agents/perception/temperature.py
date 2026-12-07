"""Temperature reader: per-sensor median, gradient and out-of-range count (PLAN §5.1)."""

import logging

from pydantic import ValidationError

from firesafety.agents.base import BaseAgent
from firesafety.agents.perception.filters import (
    EventCounter,
    SampleBuffer,
    in_range,
    median_value,
    slope_per_min,
)
from firesafety.common import ids, topics
from firesafety.common.clock import SimClock
from firesafety.common.config import AppConfig
from firesafety.common.messages import RawTemperature, TemperatureReading, TemperatureSensorReading
from firesafety.common.mqtt import Bus, Payload

log = logging.getLogger(__name__)


class TemperatureReaderAgent(BaseAgent):
    def __init__(
        self, block: str, machine: str, sensors: list[str], bus: Bus, clock: SimClock, config: AppConfig
    ) -> None:
        super().__init__(ids.reader_agent_id("temperature", block, machine), bus, clock, config)
        self.block = block
        self.machine = machine
        keep = config.rules.readers.buffer_s
        self._buffers = {s: SampleBuffer[float](keep) for s in sensors}
        self._rejected = {s: EventCounter(keep) for s in sensors}

    async def setup(self) -> None:
        for sensor in self._buffers:
            await self.subscribe(
                topics.raw_node(self.block, ids.node_id(self.block, self.machine, sensor)), self._on_raw
            )

    async def _on_raw(self, topic: str, payload: Payload) -> None:
        try:
            sample = RawTemperature.model_validate(payload)
        except ValidationError:
            log.debug("invalid raw sample on %s", topic)
            return
        sensor = ids.parse_node_id(sample.src)[2]
        if sensor not in self._buffers:
            return
        if in_range(self.config.rules.plausible_range, "temperature", sample.value):
            self._buffers[sensor].add(sample.sim_time, sample.value)
        else:
            self._rejected[sensor].add(sample.sim_time)

    async def on_tick(self, now: float) -> None:
        r = self.config.rules.readers
        sensors = {
            sensor: TemperatureSensorReading(
                value=median_value(buffer, now, r.median_window_s, r.stale_after_s),
                dT_dt=slope_per_min(buffer.recent(now, r.slope_window_s), r.slope_min_span_s),
                out_of_range_30s=self._rejected[sensor].count(now, r.out_of_range_window_s),
            )
            for sensor, buffer in self._buffers.items()
        }
        topic = topics.machine_reading(self.block, self.machine, "temperature")
        await self.publish(topic, TemperatureReading, sensors=sensors)
