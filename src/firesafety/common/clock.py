"""Follower of the simulation clock (`sim/clock`, PLAN §2.4)."""

from collections.abc import Awaitable, Callable

from firesafety.common import topics
from firesafety.common.enums import ClockState
from firesafety.common.messages import SimClockMessage
from firesafety.common.mqtt import Bus, Payload

TickCallback = Callable[[float], Awaitable[None]]
NewRunCallback = Callable[[str], Awaitable[None]]


class SimClock:
    """Current simulation time and run, taken from `sim/clock`.

    * `on_new_run(cb)`: called with the new `run_id` whenever it changes (also with `""` when the simulator
      returns to idle). Components reset their run state there.
    * `on_tick(cb)`: called with `now` on every clock message while the state is `running`.
    """

    def __init__(self) -> None:
        self.now: float = 0.0
        self.run_id: str = ""
        self.scenario_id: str = ""
        self.speed: float = 1.0
        self.state: ClockState = ClockState.IDLE
        self._tick_callbacks: list[TickCallback] = []
        self._new_run_callbacks: list[NewRunCallback] = []

    @property
    def running(self) -> bool:
        return self.state == ClockState.RUNNING

    async def attach(self, bus: Bus) -> None:
        await bus.subscribe(topics.SIM_CLOCK, self._on_message)

    def on_tick(self, callback: TickCallback) -> None:
        self._tick_callbacks.append(callback)

    def on_new_run(self, callback: NewRunCallback) -> None:
        self._new_run_callbacks.append(callback)

    async def _on_message(self, topic: str, payload: Payload) -> None:
        await self.update(SimClockMessage.model_validate(payload))

    async def update(self, msg: SimClockMessage) -> None:
        new_run = msg.run_id != self.run_id
        self.run_id = msg.run_id
        self.scenario_id = msg.scenario_id
        self.speed = msg.speed
        self.state = msg.state
        self.now = msg.sim_time
        if new_run:
            for callback in list(self._new_run_callbacks):
                await callback(self.run_id)
        if self.running:
            for callback in list(self._tick_callbacks):
                await callback(self.now)
