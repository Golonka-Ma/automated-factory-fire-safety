"""Run lifecycle of services started next to the simulator (PLAN §2.4): readiness and self-exit."""

import asyncio
import logging

from firesafety.common import topics
from firesafety.common.clock import SimClock
from firesafety.common.enums import ClockState, ReadyComponent
from firesafety.common.envelope import make
from firesafety.common.messages import SimReady
from firesafety.common.mqtt import Bus

log = logging.getLogger(__name__)


class RunLifecycle:
    """Announces `sim/ready` and decides when a component may exit.

    * With `run_id` (bench mode): publishes `sim/ready` for that run every 1 s (wall) until the run is
      running; `run_until_done()` returns `exit_delay_s` after `sim/clock` reports `finished` for it, or
      after `start_timeout_s` if the run never starts (e.g. the simulator of an interrupted bench run died).
    * Without `run_id` (service mode): publishes `sim/ready` with `run_id = ""` every 1 s while the clock is
      idle; `run_until_done()` never returns.
    """

    def __init__(
        self,
        bus: Bus,
        clock: SimClock,
        component: ReadyComponent,
        run_id: str | None,
        exit_delay_s: float = 5.0,
        start_timeout_s: float = 60.0,
    ) -> None:
        self._bus = bus
        self._clock = clock
        self._component = component
        self._run_id = run_id
        self._exit_delay_s = exit_delay_s
        self._start_timeout_s = start_timeout_s
        self._started = False

    def _own_run_started(self) -> bool:
        if self._run_id is None or self._clock.run_id != self._run_id:
            return False
        return self._clock.state != ClockState.IDLE

    async def announce_ready(self) -> None:
        msg = make(
            SimReady,
            src=self._component.value,
            sim_time=0.0,
            run_id=self._run_id or "",
            component=self._component,
        )
        await self._bus.publish(topics.SIM_READY, msg)

    async def run_until_done(self) -> None:
        loop = asyncio.get_running_loop()
        waiting_since = loop.time()
        finished_at: float | None = None
        while True:
            if self._run_id is not None:
                if self._own_run_started():
                    self._started = True
                if not self._started:
                    if loop.time() - waiting_since >= self._start_timeout_s:
                        timeout = self._start_timeout_s
                        log.warning("run %s did not start within %.0f s; exiting", self._run_id, timeout)
                        return
                    await self.announce_ready()
                elif self._clock.state == ClockState.FINISHED and finished_at is None:
                    finished_at = loop.time()
                if finished_at is not None and loop.time() - finished_at >= self._exit_delay_s:
                    return
            elif self._clock.state == ClockState.IDLE:
                await self.announce_ready()
            await asyncio.sleep(1.0 if finished_at is None else 0.2)
