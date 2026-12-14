"""Zone Agent shell (PLAN §5.4.1, §5.4.2): zone risk, confirmation, timers, incident, commands, status.


The decider (deterministic FSM or LangGraph) proposes the next state and the commands; the shell checks
them with the guards (PLAN §5.9), sends them and tracks their acks.
"""

import logging
import time

from pydantic import ValidationError

from firesafety.agents.decision.contracts import (
    DecisionError,
    MachineSummary,
    ZoneActionInfo,
    ZoneCommand,
    ZoneContext,
    ZoneDecider,
    ZoneProposal,
    ZoneSensorSummary,
    ZoneTimers,
)
from firesafety.agents.decision.guards import GuardOutcome, check_zone_proposal
from firesafety.agents.decision.shell import DecisionAgent
from firesafety.common import ids, topics
from firesafety.common.clock import SimClock
from firesafety.common.config import AppConfig
from firesafety.common.enums import (
    AuthorityLevel,
    DecisionEngine,
    HealthVerdict,
    HvacMode,
    IsolationState,
    RiskLevel,
    SuppressionAuthority,
    SuppressionState,
    SystemState,
    at_least,
    max_level,
    rank,
)
from firesafety.common.envelope import make
from firesafety.common.messages import (
    Ack,
    Command,
    FactoryEmergency,
    FireOrigin,
    MachineStatus,
    OperatorReset,
    Verdict,
    WorkersStatus,
    ZoneAction,
    ZoneGasReading,
    ZoneStatus,
)
from firesafety.common.mqtt import Bus, Payload

log = logging.getLogger(__name__)


VALID = (HealthVerdict.TRUSTED, HealthVerdict.DEGRADED)
MIN_CONFIRMATION_SOURCES = 2


class ZoneAgent(DecisionAgent):
    def __init__(
        self,
        block: str,
        decider: ZoneDecider,
        bus: Bus,
        clock: SimClock,
        config: AppConfig,
        engine: DecisionEngine,
    ) -> None:
        super().__init__(ids.zone_agent_id(block), bus, clock, config, engine)
        self.block = block
        self.decider = decider
        topo = config.topology
        self._machine_ids = sorted(topo.blocks[block].machines)
        self._machine_status: dict[str, MachineStatus] = {}
        self._zone_nodes = [n.node_id for n in topo.zone_nodes(block)]
        self._zone_gas: ZoneGasReading | None = None
        self._zone_verdicts: dict[str, tuple[HealthVerdict, float]] = {}
        self.occupancy = topo.blocks[block].occupancy
        self.man_down_ids: list[str] = []
        self.hvac_mode = HvacMode.NORMAL
        self.authority = SuppressionAuthority.ZONE
        self.state = SystemState.OBSERVATION
        self.state_since = 0.0
        self.incident_id: str | None = None
        self._incident_count = 0
        self.actions: list[ZoneActionInfo] = []
        self._sent: dict[str, ZoneActionInfo] = {}
        self._risk_le_notice_since: float | None = 0.0
        self._critical_since: dict[str, float] = {}
        self._first_response_at: dict[str, float] = {}
        self._last_reason = "start"
        self._last_status_key: tuple | None = None

    # Subscriptions

    async def setup(self) -> None:
        b = self.block
        await self.subscribe(topics.block_machine_statuses(b), self._on_machine_status)
        await self.subscribe(topics.zone_gases(b), self._on_zone_gases)
        await self.subscribe(topics.workers(b), self._on_workers)
        for node in self._zone_nodes:
            await self.subscribe(topics.health_verdict(node), self._on_verdict)
        await self.subscribe(topics.block_cmd_acks(b), self._on_ack)
        await self.subscribe(topics.FACTORY_EMERGENCY, self._on_emergency)
        await self.subscribe(topics.OPERATOR_RESET, self._on_reset)

    async def _on_machine_status(self, topic: str, payload: Payload) -> None:
        try:
            status = MachineStatus.model_validate(payload)
        except ValidationError:
            return
        machine = topics.parse(topic).machine or ""
        self._machine_status[machine] = status
        await self.decide_and_apply(f"machine_status:{machine}")

    async def _on_zone_gases(self, topic: str, payload: Payload) -> None:
        try:
            self._zone_gas = ZoneGasReading.model_validate(payload)
        except ValidationError:
            return
        await self.decide_and_apply("zone_gases")

    async def _on_workers(self, topic: str, payload: Payload) -> None:
        try:
            workers = WorkersStatus.model_validate(payload)
        except ValidationError:
            return
        self.occupancy, self.man_down_ids = workers.occupancy, list(workers.man_down_ids)

    async def _on_verdict(self, topic: str, payload: Payload) -> None:
        try:
            verdict = Verdict.model_validate(payload)
        except ValidationError:
            return
        self._zone_verdicts[topics.parse(topic).node or ""] = (verdict.verdict, verdict.quality)

    async def _on_ack(self, topic: str, payload: Payload) -> None:
        try:
            ack = Ack.model_validate(payload)
        except ValidationError:
            return
        action = self._sent.get(ack.cmd_msg_id)
        if action is None:
            return
        action.result = ack.result.value
        self.memory.event(self.clock.now, "ack", f"{action.action} {action.machine_id or ''} {ack.result}")
        if action.action == "hvac_mode" and ack.result.value == "DONE" and action.mode is not None:
            self.hvac_mode = action.mode
        await self.decide_and_apply("ack")

    async def _on_emergency(self, topic: str, payload: Payload) -> None:
        try:
            emergency = FactoryEmergency.model_validate(payload)
        except ValidationError:
            return
        self.authority = emergency.suppression_authority.get(self.block, SuppressionAuthority.ZONE)

    async def _on_reset(self, topic: str, payload: Payload) -> None:
        try:
            reset = OperatorReset.model_validate(payload)
        except ValidationError:
            return
        if reset.target != self.block:
            return
        now = self.clock.now
        for machine_id, status in self._machine_status.items():
            if status.isolation_state in (IsolationState.DERATED, IsolationState.ISOLATED):
                reason = "operator reset"
                await self._send_command("reset", machine_id, None, None, AuthorityLevel.A2, reason, now)
        if self.hvac_mode == HvacMode.CONTAINMENT:
            command = ZoneCommand(action="hvac_mode", mode=HvacMode.NORMAL)
            await self._send(command, now, "operator reset")
        self._close_incident()
        self._set_state(SystemState.OBSERVATION, now)
        self._last_reason = "operator reset"
        await self._publish_status(force=True)

    async def on_tick(self, now: float) -> None:
        if self.state != SystemState.OBSERVATION:
            await self.decide_and_apply("tick")
        await self._publish_status(force=True)

    # Zone picture

    def zone_sensors(self) -> tuple[ZoneSensorSummary, list[str], float]:
        """(zone sensor summary, zone confirmation sources, min quality) from valid zone sensors."""
        ind = self.config.rules.zone_indicators
        values: dict[str, list[float]] = {"co": [], "h2": [], "smoke": []}
        qualities: list[float] = []
        if self._zone_gas is not None:
            for sensor, gas in self._zone_gas.sensors.items():
                node = ids.node_id(self.block, ids.ZONE, sensor)
                verdict, quality = self._zone_verdicts.get(node, (None, 1.0))
                if verdict is not None and verdict not in VALID:
                    continue
                qualities.append(quality)
                for name in values:
                    value = getattr(gas, name)
                    if value is not None:
                        values[name].append(value)
        co, h2, smoke = (max(values[n]) if values[n] else None for n in ("co", "h2", "smoke"))
        groups = (("co", co, ind.co), ("h2", h2, ind.h2), ("smoke", smoke, ind.smoke))
        warning = [n for n, v, th in groups if v is not None and th.warning is not None and v >= th.warning]
        notice = [n for n, v, th in groups if v is not None and v >= th.notice]
        level = RiskLevel.WARNING if len(warning) >= 2 else RiskLevel.NOTICE if notice else RiskLevel.NORMAL
        sources: list[str] = []
        if (co is not None and co >= ind.co.notice) or (h2 is not None and h2 >= ind.h2.notice):
            sources.append("zone_gas")
        if smoke is not None and smoke >= ind.smoke.notice:
            sources.append("zone_smoke")
        return ZoneSensorSummary(co=co, h2=h2, smoke=smoke, level=level), sources, min(qualities, default=1.0)

    def machine_summaries(self, zone_sources: list[str]) -> dict[str, MachineSummary]:
        default_discharges = self.config.topology.suppression_units
        result: dict[str, MachineSummary] = {}
        for machine_id in self._machine_ids:
            status = self._machine_status.get(machine_id)
            if status is None:
                kind = self.config.topology.blocks[self.block].machines[machine_id].suppression
                result[machine_id] = MachineSummary(
                    risk_level=RiskLevel.NORMAL,
                    level_since=0.0,
                    risk_score=0,
                    fire_class_hint=None,
                    isolation_state=IsolationState.ENERGIZED,
                    derate_percent=100,
                    suppression_state=SuppressionState.READY,
                    discharges_left=default_discharges[kind].discharges,
                    confirmation=sorted(zone_sources),
                )
                continue
            result[machine_id] = MachineSummary(
                risk_level=status.risk_level,
                level_since=status.level_since,
                risk_score=status.risk_score,
                fire_class_hint=status.fire_class_hint,
                isolation_state=status.isolation_state,
                derate_percent=status.derate_percent,
                suppression_state=status.suppression_state,
                discharges_left=status.discharges_left,
                confirmation=sorted(set(status.machine_sources) | set(zone_sources)),
            )
        return result

    def _update_timers(self, zone_risk: RiskLevel, machines: dict[str, MachineSummary], now: float) -> None:
        if at_least(zone_risk, RiskLevel.WARNING):
            self._risk_le_notice_since = None
        elif self._risk_le_notice_since is None:
            self._risk_le_notice_since = now
        for machine_id, m in machines.items():
            if m.risk_level == RiskLevel.CRITICAL:
                self._critical_since.setdefault(machine_id, now)
            else:
                self._critical_since.pop(machine_id, None)

    def context(self) -> tuple[ZoneContext, float]:
        now = self.clock.now
        sensors, zone_sources, sensor_quality = self.zone_sensors()
        machines = self.machine_summaries(zone_sources)
        zone_risk = max_level(sensors.level, *(m.risk_level for m in machines.values()))
        self._update_timers(zone_risk, machines, now)
        qualities = [s.quality for s in self._machine_status.values()] + [sensor_quality]
        ctx = ZoneContext(
            block_id=self.block,
            sim_time=now,
            system_state=self.state,
            state_since=self.state_since,
            incident_id=self.incident_id,
            machines=machines,
            zone_sensors=sensors,
            zone_sources=zone_sources,
            zone_risk=zone_risk,
            timers=ZoneTimers(
                zone_risk_le_notice_since=self._risk_le_notice_since,
                critical_since=dict(self._critical_since),
                first_response_at=dict(self._first_response_at),
            ),
            occupancy=self.occupancy,
            man_down_ids=list(self.man_down_ids),
            hvac_mode=self.hvac_mode,
            actions=[a.model_copy() for a in self.actions],
            suppression_authority=self.authority,
            zone_rules=self.config.rules.zone,
            zone_indicators=self.config.rules.zone_indicators,
        )
        return ctx, min(qualities)

    # Decision

    async def run_decision(self, trigger: str) -> None:
        now = self.clock.now
        ctx, _ = self.context()
        zs = ctx.zone_sensors
        metrics = {
            "zone_risk": rank(ctx.zone_risk),
            "zone.co": zs.co,
            "zone.h2": zs.h2,
            "zone.smoke": zs.smoke,
        }
        self.memory.record(now, metrics)
        if self.state == SystemState.OBSERVATION and not at_least(ctx.zone_risk, RiskLevel.WARNING):
            await self._publish_status()
            return
        started = time.perf_counter()
        proposal: ZoneProposal | None = None
        error: str | None = None
        meta: dict = {}
        try:
            result = await self.decider.decide(ctx, self.memory.view())
            proposal, meta = result.proposal, result.meta
        except DecisionError as exc:
            error = str(exc)
        wall_ms = (time.perf_counter() - started) * 1000.0
        # A slow (LLM) decision runs in the background; the zone may have changed meanwhile. A deterministic
        # decision returns without yielding, so these checks never fire in Stage 1.
        if self.stopped:
            return
        if self.state != ctx.system_state or self.incident_id != ctx.incident_id:
            self.request_decision(trigger)
            return
        outcome = (
            check_zone_proposal(ctx, proposal, self.config.rules.guards)
            if proposal is not None
            else GuardOutcome(next_state=self.state)
        )
        command_key = tuple((c.action, c.machine_id, c.percent, c.mode) for c in outcome.commands)
        key = (outcome.next_state, command_key)
        if meta.get("llm") or error:
            actions = ", ".join(f"{c.action} {c.machine_id or c.mode or ''}" for c in outcome.commands)
            log.info(
                "%s t=%.0f %s -> %s [%s] %.1f s%s",
                self.agent_id,
                now,
                trigger,
                outcome.next_state.value,
                actions,
                wall_ms / 1000.0,
                f" error: {error}" if error else f" | {proposal.reason if proposal else ''}",
            )
        await self.publish_trace(
            trigger=trigger,
            triggered_at=now,
            context=ctx,
            proposal=proposal,
            wall_ms=wall_ms,
            key=key,
            rejections=outcome.rejections,
            error=error,
            meta=meta,
        )
        if proposal is None:
            return
        await self._apply(outcome, proposal.reason, self.clock.now)

    async def _apply(self, outcome: GuardOutcome, reason: str, now: float) -> None:
        previous = self.state
        if outcome.next_state != previous:
            if previous == SystemState.OBSERVATION:
                self._open_incident()
            self._set_state(outcome.next_state, now)
        for command in outcome.commands:
            await self._send(command, now, reason)
        if self.state == SystemState.OBSERVATION and previous != SystemState.OBSERVATION:
            self._close_incident()
        self._last_reason = reason
        await self._publish_status(force=outcome.next_state != previous or bool(outcome.commands))

    def _set_state(self, state: SystemState, now: float) -> None:
        if state != self.state:
            self.memory.event(now, "state", f"{self.state} -> {state}")
            self.state, self.state_since = state, now

    def _open_incident(self) -> None:
        self._incident_count += 1
        self.incident_id = ids.incident_id(self.block, self._incident_count)
        self.actions = []
        self._first_response_at = {}

    def _close_incident(self) -> None:
        self.incident_id = None
        self.actions = []
        self._first_response_at = {}

    async def _send(self, command: ZoneCommand, now: float, reason: str) -> None:
        authority = AuthorityLevel.A3 if command.action == "suppress" else AuthorityLevel.A2
        await self._send_command(
            command.action, command.machine_id, command.percent, command.mode, authority, reason, now
        )
        if command.action in ("isolate", "suppress") and command.machine_id is not None:
            self._first_response_at.setdefault(command.machine_id, now)

    async def _send_command(
        self,
        action: str,
        machine_id: str | None,
        percent: int | None,
        mode: HvacMode | None,
        authority: AuthorityLevel,
        reason: str,
        now: float,
    ) -> None:
        if action == "hvac_mode":
            topic, params = topics.cmd_hvac_mode(self.block), {"mode": mode.value if mode else None}
        else:
            topic = topics.cmd_machine(self.block, machine_id or "", action)
            params = {"percent": percent} if action == "derate" else {}
        message = self._make_command(authority, params, reason)
        info = ZoneActionInfo(
            action=action,
            machine_id=machine_id,
            percent=percent,
            mode=mode,
            result="pending",
            sim_time=now,
        )
        self._sent[message.msg_id] = info
        if self.incident_id is not None:
            self.actions.append(info)
        await self.bus.publish(topic, message)

    def _make_command(self, authority: AuthorityLevel, params: dict, reason: str) -> Command:
        return make(
            Command,
            src=self.agent_id,
            sim_time=self.clock.now,
            run_id=self.clock.run_id,
            authority_level=authority,
            params=params,
            reason=reason,
            incident_id=self.incident_id,
        )

    # Status

    async def _publish_status(self, force: bool = False) -> None:
        ctx, quality = self.context()
        confirmed = {
            machine_id: m
            for machine_id, m in ctx.machines.items()
            if m.risk_level == RiskLevel.CRITICAL and len(m.confirmation) >= MIN_CONFIRMATION_SOURCES
        }
        origin = None
        if confirmed:
            machine_id = max(confirmed, key=lambda mid: confirmed[mid].risk_score)
            sources = len(confirmed[machine_id].confirmation)
            confidence = min(1.0, sources / self.config.rules.fire_origin_confidence_sources)
            origin = FireOrigin(machine_id=machine_id, confidence=confidence)
        results = tuple(a.result for a in self.actions)
        key = (self.state, ctx.zone_risk, bool(confirmed), self.incident_id, self.hvac_mode, results)
        if not force and key == self._last_status_key:
            return
        self._last_status_key = key
        await self.publish(
            topics.block_status(self.block),
            ZoneStatus,
            system_state=self.state,
            state_since=self.state_since,
            zone_risk=ctx.zone_risk,
            incident_id=self.incident_id,
            fire_detected=bool(confirmed),
            fire_origin=origin,
            confirmation={mid: m.confirmation for mid, m in ctx.machines.items() if m.confirmation},
            occupancy=self.occupancy,
            man_down_ids=self.man_down_ids,
            hvac_mode=self.hvac_mode,
            actions=[
                ZoneAction(
                    cmd=a.action,
                    target=ids.machine_ref(self.block, a.machine_id) if a.machine_id else self.block,
                    result=None if a.result == "pending" else a.result,
                    sim_time=a.sim_time,
                )
                for a in self.actions
            ],
            reason=self._last_reason,
            quality=quality,
        )
