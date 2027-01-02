"""Simulation engine: run lifecycle, main loop and publishing (PLAN §2.4, §6.1).

Lifecycle: `idle` (no scenario; idle clock every 1 s wall) -> `load` -> optional `wait_ready` -> `start` ->
`running` (steps of `dt_s`) -> `finished`. In service mode (`serve`) the engine then returns to idle and
waits for the next `sim/control`.
"""

import asyncio
import logging
from pathlib import Path
from typing import Any

import numpy as np
from pydantic import ValidationError

from firesafety.common import ids, topics
from firesafety.common import messages as m
from firesafety.common.config import AppConfig
from firesafety.common.enums import ClockState, NodeKind, RequestState, SimAction
from firesafety.common.envelope import Envelope, make
from firesafety.common.mqtt import Bus, Payload
from firesafety.sim.faults import FaultBook
from firesafety.sim.physics import PhysicalModel
from firesafety.sim.plc import PLC_PATTERNS, MockPlc
from firesafety.sim.scenario import (
    OperatorAction,
    Scenario,
    load_scenario_by_id,
    target_kind,
    validate_scenario,
)
from firesafety.sim.sensors import SensorModel
from firesafety.sim.workers import WorkerModel

log = logging.getLogger(__name__)


RAW_MODELS: dict[NodeKind, type[Envelope]] = {
    NodeKind.TEMPERATURE: m.RawTemperature,
    NodeKind.GAS: m.RawGas,
    NodeKind.ENERGY: m.RawEnergy,
    NodeKind.ZONE_GAS: m.RawZoneGas,
    NodeKind.AIRFLOW: m.RawAirflow,
}
EPS = 1e-9


def _every(period_s: float, dt: float) -> int:
    return max(1, round(period_s / dt))


def _due(action: OperatorAction) -> float:
    return action.t if action.t is not None else 0.0


class _Run:
    """State of one loaded scenario run."""

    def __init__(self, scenario: Scenario, seed: int, run_id: str, config: AppConfig) -> None:
        self.scenario = scenario
        self.seed = seed
        self.run_id = run_id
        self.rng = np.random.default_rng(seed)
        self.model = PhysicalModel(scenario, config.topology, config.simulator, self.rng)
        self.faults = FaultBook(list(scenario.faults))
        self.sensors = SensorModel(config.simulator, self.rng)
        self.plc = MockPlc(self.model, config.simulator.plc_delay_s)
        self.workers = WorkerModel(config.topology, scenario.initial.occupancy, config.simulator.workers)
        self.events = sorted(scenario.events, key=lambda e: e.t)
        self.operator = sorted((o for o in scenario.operator if o.t is not None), key=_due)
        # Actions timed relative to an A4 request; scheduled when a new request arrives.
        self.after_request = [o for o in scenario.operator if o.after_request_s is not None]
        self.requests_seen: set[str] = set()
        self.next_event = 0
        self.next_operator = 0
        self.step = 0
        self.now = 0.0


class Simulator:
    def __init__(self, bus: Bus, config: AppConfig, scenarios_dir: Path, speed: float = 1.0) -> None:
        self.bus = bus
        self.config = config
        self.scenarios_dir = scenarios_dir
        self.speed = speed
        self.state = ClockState.IDLE
        self.run: _Run | None = None
        sim = config.simulator
        self.dt = sim.dt_s
        self._raw_every = _every(1.0 / sim.raw_rate_hz, self.dt)
        self._clock_every = _every(sim.clock_period_s, self.dt)
        self._heartbeat_every = _every(sim.heartbeat_period_s, self.dt)
        self._nodes = config.topology.nodes()
        self._ready: dict[str, set[str]] = {}
        self._start_requested = False

    @property
    def running(self) -> bool:
        return self.state == ClockState.RUNNING

    async def setup(self) -> None:
        await self.bus.subscribe(topics.SIM_CONTROL, self._on_control)
        await self.bus.subscribe(topics.SIM_READY, self._on_ready)
        await self.bus.subscribe(topics.EMERGENCY_EVACUATION, self._on_evacuation)
        await self.bus.subscribe(topics.FACTORY_OPERATOR_REQUEST, self._on_request)
        for pattern in PLC_PATTERNS:
            await self.bus.subscribe(pattern, self._on_command)

    # lifecycle

    def load(self, scenario_id: str, seed: int = 1, run_id: str | None = None) -> str:
        """Load a scenario (not started yet); returns the run id."""
        if self.running:
            raise RuntimeError("cannot load while a scenario is running")
        scenario = load_scenario_by_id(scenario_id, self.scenarios_dir)
        validate_scenario(scenario, self.config.topology)
        rid = run_id or ids.run_id(scenario.scenario_id, seed)
        self.run = _Run(scenario, seed, rid, self.config)
        self.state = ClockState.IDLE
        log.info("loaded scenario %s (seed %d) as run %s", scenario.scenario_id, seed, rid)
        return rid

    async def wait_ready(self, components: set[str], timeout_s: float = 30.0) -> None:
        """Wait for `sim/ready` from every component for the loaded run; raises `TimeoutError`."""
        if self.run is None:
            raise RuntimeError("no scenario loaded")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        while True:
            missing = components - self._ready.get(self.run.run_id, set())
            if not missing:
                return
            if loop.time() > deadline:
                raise TimeoutError(f"components not ready for run {self.run.run_id}: {sorted(missing)}")
            await asyncio.sleep(0.05)

    async def start(self) -> None:
        if self.run is None:
            raise RuntimeError("no scenario loaded")
        run = self.run
        self.state = ClockState.RUNNING
        data = {"scenario_id": run.scenario.scenario_id, "seed": run.seed, "speed": self.speed}
        await self._truth("scenario_start", None, data)
        for fault in run.faults.faults:
            if fault.t <= 0:
                await self._truth("fault", fault.node, fault.model_dump(mode="json"))
        await self._apply_scripted(0.0)
        await self._publish_tick()

    async def step(self) -> None:
        """Advance one step of `dt_s` (PLAN §6.1)."""
        run = self.run
        if run is None or not self.running:
            return
        previous = run.now
        run.step += 1
        run.now = run.step * self.dt
        now = run.now
        for pending in run.plc.due(now):
            result, detail = run.plc.apply(pending, now)
            ack_fields = {"cmd_msg_id": pending.command.msg_id, "result": result, "detail": detail}
            await self._publish(topics.ack_for(pending.topic), m.Ack, **ack_fields)
            await self._truth("effect", pending.topic, {"result": result.value, "detail": detail})
        for fault in run.faults.activated_between(previous, now):
            await self._truth("fault", fault.node, fault.model_dump(mode="json"))
        await self._apply_scripted(now)
        run.workers.step(now)
        await self._publish_tick()
        if now >= run.scenario.duration_s - EPS:
            await self.finish()

    async def finish(self) -> None:
        if self.run is None or not self.running:
            return
        self.state = ClockState.FINISHED
        await self._publish_clock()
        await self._truth("scenario_end", None, {})
        log.info("run %s finished at t=%.1f", self.run.run_id, self.run.now)

    async def run_scenario(self) -> None:
        """Step until the scenario finishes, pacing `dt_s / speed` of wall-clock time per step."""
        loop = asyncio.get_running_loop()
        next_wall = loop.time()
        while self.running:
            await self.step()
            next_wall += self.dt / self.speed
            await asyncio.sleep(max(0.0, next_wall - loop.time()))

    async def serve(self) -> None:
        """Service mode: idle clock every 1 s; runs scenarios started through `sim/control`."""
        loop = asyncio.get_running_loop()
        last_idle = -1.0
        while True:
            if self._start_requested:
                self._start_requested = False
                await self.start()
                await self.run_scenario()
                self.run = None
                self.state = ClockState.IDLE
                last_idle = -1.0
                continue
            if self.run is None and loop.time() - last_idle >= 1.0:
                await self._publish_clock()
                last_idle = loop.time()
            await asyncio.sleep(0.05)

    # scripted events and operator

    async def _apply_scripted(self, now: float) -> None:
        run = self.run
        assert run is not None
        topology = self.config.topology
        while run.next_event < len(run.events) and run.events[run.next_event].t <= now + EPS:
            event = run.events[run.next_event]
            run.next_event += 1
            if target_kind(event.target, topology) == "workers":
                for param, value in event.set.items():
                    if param == "man_down":
                        run.workers.set_man_down(str(value))
            else:
                for param, value in event.set.items():
                    run.model.set_param(event.target, param, value, event.t, "event")
            await self._truth("scenario_event", event.target, {"set": event.set})
        while run.next_operator < len(run.operator) and run.operator[run.next_operator].t <= now + EPS:
            action = run.operator[run.next_operator]
            run.next_operator += 1
            if action.action == "veto":
                await self._publish(topics.OPERATOR_VETO, m.OperatorVeto, src=ids.OPERATOR)
            elif action.target is not None:
                reset_fields = {"src": ids.OPERATOR, "target": action.target}
                await self._publish(topics.OPERATOR_RESET, m.OperatorReset, **reset_fields)
            else:
                log.warning("operator reset at t=%s has no target; ignored", action.t)
                continue
            await self._truth("operator", action.target, {"action": action.action})

    # publishing

    async def _publish(
        self, topic: str, model: type[Envelope], src: str = ids.SIMULATOR, **fields: Any
    ) -> None:
        run = self.run
        sim_time = run.now if run is not None and self.state != ClockState.IDLE else 0.0
        run_id = run.run_id if run is not None and self.state != ClockState.IDLE else ""
        message = make(model, src=src, sim_time=sim_time, run_id=run_id, **fields)
        await self.bus.publish(topic, message)

    async def _truth(self, event: str, target: str | None, data: dict[str, Any]) -> None:
        await self._publish(topics.SIM_TRUTH, m.SimTruth, event=event, target=target, data=data)

    async def _publish_clock(self) -> None:
        active = self.run is not None and self.state != ClockState.IDLE
        scenario_id = self.run.scenario.scenario_id if active and self.run is not None else ""
        clock_fields = {"scenario_id": scenario_id, "state": self.state, "speed": self.speed}
        await self._publish(topics.SIM_CLOCK, m.SimClockMessage, **clock_fields)

    async def _publish_tick(self) -> None:
        run = self.run
        assert run is not None
        k, now = run.step, run.now
        if k % self._raw_every == 0:
            for node in self._nodes:
                if run.faults.is_dead(node.node_id, now):
                    continue
                values = run.sensors.sample(node, run.model, run.faults, now)
                topic = topics.raw_node(node.block, node.node_id)
                await self._publish(topic, RAW_MODELS[node.kind], src=node.node_id, **values)
        if k % self._clock_every == 0:
            await self._publish_clock()
            for block in self.config.topology.blocks:
                occupancy, at_assembly, man_down = run.workers.status(block)
                await self._publish(
                    topics.raw_workers(block),
                    m.RawWorkers,
                    occupancy=occupancy,
                    at_assembly=at_assembly,
                    man_down_ids=man_down,
                )
        if k % self._heartbeat_every == 0:
            for node in self._nodes:
                if run.faults.is_dead(node.node_id, now):
                    continue
                link = run.sensors.link(node, run.faults, now)
                await self._publish(
                    topics.health_heartbeat(node.node_id),
                    m.Heartbeat,
                    src=node.node_id,
                    alive=True,
                    uptime_s=now,
                    battery_pct=link["battery_pct"],
                )
                await self._publish(
                    topics.health_link(node.node_id),
                    m.LinkQuality,
                    src=node.node_id,
                    rssi_dbm=link["rssi_dbm"],
                    packet_loss_pct=link["packet_loss_pct"],
                )

    # handlers

    async def _on_control(self, topic: str, payload: Payload) -> None:
        try:
            msg = m.SimControl.model_validate(payload)
        except ValidationError as exc:
            log.warning("invalid sim/control message: %s", exc)
            return
        if msg.action == SimAction.LOAD:
            if self.running:
                log.warning("sim/control load ignored: a scenario is running")
                return
            try:
                self.load(msg.scenario_id or "", msg.seed or 1, msg.load_run_id)
            except (KeyError, ValueError) as exc:
                log.error("cannot load scenario %s: %s", msg.scenario_id, exc)
                return
            if msg.speed is not None:
                self.speed = msg.speed
        elif msg.action == SimAction.START:
            if self.run is not None and not self.running:
                self._start_requested = True
        elif msg.action == SimAction.STOP:
            await self.finish()
        elif msg.action == SimAction.SET_SPEED and msg.speed is not None:
            self.speed = msg.speed
        elif msg.action == SimAction.INJECT_FAULT and msg.fault is not None and self.run is not None:
            if not self.running:
                log.warning("sim/control inject_fault ignored: no scenario running")
                return
            fault = msg.fault.model_copy(update={"t": self.run.now})
            self.run.faults.add(fault)
            await self._truth("fault", fault.node, fault.model_dump(mode="json"))

    async def _on_ready(self, topic: str, payload: Payload) -> None:
        try:
            msg = m.SimReady.model_validate(payload)
        except ValidationError:
            return
        self._ready.setdefault(msg.run_id, set()).add(msg.component.value)

    async def _on_command(self, topic: str, payload: Payload) -> None:
        if self.run is None or not self.running:
            return
        try:
            command = m.Command.model_validate(payload)
        except ValidationError as exc:
            log.warning("invalid command on %s: %s", topic, exc)
            return
        self.run.plc.submit(topic, command, self.run.now)

    async def _on_evacuation(self, topic: str, payload: Payload) -> None:
        if self.run is None or not self.running:
            return
        try:
            report = m.EvacuationReport.model_validate(payload)
        except ValidationError:
            return
        self.run.workers.set_evacuating(report.blocks, self.run.now)

    async def _on_request(self, topic: str, payload: Payload) -> None:
        """Schedule the operator actions timed relative to a new pending A4 request."""
        run = self.run
        if run is None or not self.running or not run.after_request:
            return
        try:
            request = m.OperatorRequest.model_validate(payload)
        except ValidationError:
            return
        if request.state != RequestState.PENDING or request.request_id in run.requests_seen:
            return
        run.requests_seen.add(request.request_id)
        due = [
            a.model_copy(update={"t": request.sim_time + (a.after_request_s or 0.0), "after_request_s": None})
            for a in run.after_request
        ]
        pending = run.operator[run.next_operator :] + due
        run.operator[run.next_operator :] = sorted(pending, key=_due)
