"""Energy reader: phase medians, asymmetry, leakage current, arc latch, duty state (PLAN §5.1)."""

import logging

from pydantic import ValidationError

from firesafety.agents.base import BaseAgent
from firesafety.agents.perception.filters import (
    EventCounter,
    SampleBuffer,
    in_range,
    median_value,
    median_vector,
    phase_asymmetry,
)
from firesafety.common import ids, topics
from firesafety.common.clock import SimClock
from firesafety.common.config import AppConfig
from firesafety.common.enums import DutyState
from firesafety.common.messages import EnergyReading, RawEnergy
from firesafety.common.mqtt import Bus, Payload

log = logging.getLogger(__name__)


class EnergyReaderAgent(BaseAgent):
    def __init__(
        self, block: str, machine: str, sensor: str, bus: Bus, clock: SimClock, config: AppConfig
    ) -> None:
        super().__init__(ids.reader_agent_id("energy", block, machine), bus, clock, config)
        self.block = block
        self.machine = machine
        self.node = ids.node_id(block, machine, sensor)
        keep = config.rules.readers.buffer_s
        self._currents = SampleBuffer[list[float]](keep)
        self._voltages = SampleBuffer[list[float]](keep)
        self._leak = SampleBuffer[float](keep)
        self._arcs = EventCounter(keep)
        self._rejected = EventCounter(keep)
        self._duty: tuple[float, DutyState] | None = None

    async def setup(self) -> None:
        await self.subscribe(topics.raw_node(self.block, self.node), self._on_raw)

    async def _on_raw(self, topic: str, payload: Payload) -> None:
        try:
            sample = RawEnergy.model_validate(payload)
        except ValidationError:
            log.debug("invalid raw sample on %s", topic)
            return
        plausible = self.config.rules.plausible_range
        ok = (
            all(in_range(plausible, "i", x) for x in sample.i)
            and all(in_range(plausible, "u", x) for x in sample.u)
            and in_range(plausible, "i_leak", sample.i_leak)
        )
        t = sample.sim_time
        if not ok:
            self._rejected.add(t)
            return
        self._currents.add(t, list(sample.i))
        self._voltages.add(t, list(sample.u))
        self._leak.add(t, sample.i_leak)
        if sample.arc:
            self._arcs.add(t)
        self._duty = (t, sample.duty_state)

    async def on_tick(self, now: float) -> None:
        r = self.config.rules.readers
        i_rms = median_vector(self._currents, now, r.median_window_s, r.stale_after_s)
        duty = self._duty[1] if self._duty is not None and now - self._duty[0] <= r.stale_after_s else None
        await self.publish(
            topics.machine_reading(self.block, self.machine, "energy"),
            EnergyReading,
            i_rms=i_rms,
            u_rms=median_vector(self._voltages, now, r.median_window_s, r.stale_after_s),
            phase_asymmetry=phase_asymmetry(i_rms) if i_rms is not None else None,
            i_leak=median_value(self._leak, now, r.median_window_s, r.stale_after_s),
            arc_flag=self._arcs.count(now, r.arc_latch_s) > 0,
            duty_state=duty,
            out_of_range_30s=self._rejected.count(now, r.out_of_range_window_s),
        )
