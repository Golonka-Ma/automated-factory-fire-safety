"""Airflow reader of a block: per-sensor medians and the latest HVAC mode (PLAN §5.1)."""

import logging

from pydantic import ValidationError

from firesafety.agents.base import BaseAgent
from firesafety.agents.perception.filters import EventCounter, SampleBuffer, in_range, median_value
from firesafety.common import ids, topics
from firesafety.common.clock import SimClock
from firesafety.common.config import AppConfig
from firesafety.common.enums import HvacMode
from firesafety.common.messages import AirflowReading, AirflowSensorReading, RawAirflow
from firesafety.common.mqtt import Bus, Payload

log = logging.getLogger(__name__)


class AirflowReaderAgent(BaseAgent):
    def __init__(self, block: str, sensors: list[str], bus: Bus, clock: SimClock, config: AppConfig) -> None:
        super().__init__(ids.reader_agent_id("airflow", block, ids.ZONE), bus, clock, config)
        self.block = block
        keep = config.rules.readers.buffer_s
        self._v_air = {s: SampleBuffer[float](keep) for s in sensors}
        self._direction = {s: SampleBuffer[float](keep) for s in sensors}
        self._rejected = {s: EventCounter(keep) for s in sensors}
        self._hvac: tuple[float, HvacMode] | None = None

    async def setup(self) -> None:
        for sensor in self._v_air:
            node = ids.node_id(self.block, ids.ZONE, sensor)
            await self.subscribe(topics.raw_node(self.block, node), self._on_raw)

    async def _on_raw(self, topic: str, payload: Payload) -> None:
        try:
            sample = RawAirflow.model_validate(payload)
        except ValidationError:
            log.debug("invalid raw sample on %s", topic)
            return
        sensor = ids.parse_node_id(sample.src)[2]
        if sensor not in self._v_air:
            return
        if not in_range(self.config.rules.plausible_range, "v_air", sample.v_air):
            self._rejected[sensor].add(sample.sim_time)
            return
        self._v_air[sensor].add(sample.sim_time, sample.v_air)
        self._direction[sensor].add(sample.sim_time, sample.direction)
        self._hvac = (sample.sim_time, sample.hvac_mode)

    async def on_tick(self, now: float) -> None:
        r = self.config.rules.readers
        sensors = {
            sensor: AirflowSensorReading(
                v_air=median_value(self._v_air[sensor], now, r.median_window_s, r.stale_after_s),
                direction=median_value(self._direction[sensor], now, r.median_window_s, r.stale_after_s),
                out_of_range_30s=self._rejected[sensor].count(now, r.out_of_range_window_s),
            )
            for sensor in self._v_air
        }
        hvac = self._hvac[1] if self._hvac is not None and now - self._hvac[0] <= r.stale_after_s else None
        await self.publish(topics.airflow(self.block), AirflowReading, sensors=sensors, hvac_mode=hvac)
