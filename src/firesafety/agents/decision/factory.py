"""Factory Agent shell (PLAN §5.5.1): factory status, emergency state, incident, A4 countdown, commands.

The decider (deterministic or LangGraph) proposes evacuations, cutoffs, the suppression authority, factory
suppressions and the A4 request; the shell checks them with the guards (PLAN §5.9) and applies them.
"""

import logging
import math
import time
from dataclasses import dataclass, field
from typing import Literal

from pydantic import ValidationError

from firesafety.agents.decision.contracts import (
    A4RequestInfo,
    DecisionError,
    EvacuationInfo,
    FactoryBlock,
    FactoryCommand,
    FactoryContext,
    FactoryDecider,
    FactoryProposal,
    FireOriginInfo,
)
from firesafety.agents.decision.guards import FactoryGuardOutcome, check_factory_proposal
from firesafety.agents.decision.shell import DecisionAgent
from firesafety.common import ids, topics
from firesafety.common.clock import SimClock
from firesafety.common.config import AppConfig
from firesafety.common.enums import (
    AckResult,
    AuthorityLevel,
    DecisionEngine,
    EvacuationMode,
    RequestState,
    RiskLevel,
    SuppressionAuthority,
    SystemState,
    UtilityState,
    max_level,
    rank,
)
from firesafety.common.envelope import make
from firesafety.common.messages import (
    Ack,
    Command,
    EvacuationReport,
    FactoryEmergency,
    FactoryStatus,
    MachineStatus,
    OperatorRequest,
    OperatorVeto,
    SuppressionReport,
    ZoneStatus,
)
from firesafety.common.mqtt import Bus, Payload

log = logging.getLogger(__name__)


@dataclass
class _Block:
    occupancy: int
    system_state: SystemState = SystemState.OBSERVATION
    zone_risk: RiskLevel = RiskLevel.NORMAL
    zone_incident: str | None = None
    man_down_ids: list[str] = field(default_factory=list)
    man_down_since: float | None = None
    escalation_since: float | None = None
    fire_origin: str | None = None
    factory_suppress_issued: bool = False
    factory_suppress_ack_at: float | None = None
    discharges_left_at_escalation: int | None = None
    cutoff: Literal["pending", "DONE"] | None = None

    def clear_response(self) -> None:
        """Forget the factory response to this block (operator reset of the block, incident closed)."""
        self.factory_suppress_issued = False
        self.factory_suppress_ack_at = None
        self.discharges_left_at_escalation = None
        self.cutoff = None


@dataclass
class _Sent:
    kind: Literal["cutoff", "suppress"]
    block: str


class FactoryAgent(DecisionAgent):
    def __init__(
        self,
        decider: FactoryDecider,
        bus: Bus,
        clock: SimClock,
        config: AppConfig,
        engine: DecisionEngine,
    ) -> None:
        super().__init__(ids.FACTORY, bus, clock, config, engine)
        self.decider = decider
        topo = config.topology
        self._block_ids = sorted(topo.blocks)
        self._machines = {b: sorted(topo.blocks[b].machines) for b in self._block_ids}
        self.blocks = {b: _Block(occupancy=topo.blocks[b].occupancy) for b in self._block_ids}
        self._machine_level: dict[str, RiskLevel] = {}
        self._discharges = {
            ref.ref: topo.suppression_units[ref.suppression].discharges for ref in topo.machines()
        }
        self._evacuation: EvacuationInfo | None = None
        self._sent: dict[str, _Sent] = {}
        self.incident_id: str | None = None
        self.evacuate_blocks: list[str] = []
        self.full_evacuation = False
        self.utilities = {b: UtilityState.ACTIVE for b in self._block_ids}
        self.authority = {b: SuppressionAuthority.ZONE for b in self._block_ids}
        self.psp_called = False
        self.a4: A4RequestInfo | None = None
        self._last_emergency_key: tuple | None = None
        self._last_emergency_time = -math.inf

    @property
    def evacuation_mode(self) -> EvacuationMode:
        if self.full_evacuation:
            return EvacuationMode.FULL
        return EvacuationMode.PARTIAL if self.evacuate_blocks else EvacuationMode.NONE

    def _escalated(self) -> list[str]:
        return [b for b in self._block_ids if self.blocks[b].system_state == SystemState.ESCALATION]

    # Subscriptions

    async def setup(self) -> None:
        await self.subscribe(topics.BLOCK_STATUS_ALL, self._on_block_status)
        await self.subscribe(topics.MACHINE_STATUS_ALL, self._on_machine_status)
        await self.subscribe(topics.EMERGENCY_SUPPRESSION, self._on_suppression)
        await self.subscribe(topics.EMERGENCY_EVACUATION, self._on_evacuation)
        await self.subscribe(topics.ACK_ALL, self._on_ack)
        await self.subscribe(topics.OPERATOR_VETO, self._on_veto)

    async def _on_block_status(self, topic: str, payload: Payload) -> None:
        try:
            status = ZoneStatus.model_validate(payload)
        except ValidationError:
            return
        block = topics.parse(topic).block or ""
        blk = self.blocks.get(block)
        if blk is None:
            return
        now = self.clock.now
        previous = (blk.system_state, blk.zone_risk)
        blk.system_state, blk.zone_risk = status.system_state, status.zone_risk
        blk.zone_incident = status.incident_id
        blk.occupancy = status.occupancy
        blk.man_down_ids = list(status.man_down_ids)
        if not blk.man_down_ids:
            blk.man_down_since = None
        elif blk.man_down_since is None:
            blk.man_down_since = now
        if status.system_state == SystemState.OBSERVATION:
            blk.fire_origin = None
        elif status.fire_origin is not None:
            blk.fire_origin = status.fire_origin.machine_id
        if status.system_state == SystemState.ESCALATION:
            if blk.escalation_since is None:
                blk.escalation_since = now
            if blk.discharges_left_at_escalation is None and blk.fire_origin is not None:
                ref = ids.machine_ref(block, blk.fire_origin)
                blk.discharges_left_at_escalation = self._discharges.get(ref)
        else:
            blk.escalation_since = None
        if previous[0] == SystemState.ESCALATION and status.system_state != SystemState.ESCALATION:
            # operator reset of the block: its machines are restored by the zone reset
            self.utilities[block] = UtilityState.ACTIVE
            self.authority[block] = SuppressionAuthority.ZONE
            blk.clear_response()
            self.memory.event(now, "block_reset", block)
        await self._sync_incident(now)
        if previous != (blk.system_state, blk.zone_risk):
            await self.decide_and_apply(f"block_status:{block}")

    async def _on_machine_status(self, topic: str, payload: Payload) -> None:
        try:
            status = MachineStatus.model_validate(payload)
        except ValidationError:
            return
        info = topics.parse(topic)
        ref = ids.machine_ref(info.block or "", info.machine or "")
        self._machine_level[ref] = status.risk_level
        self._discharges[ref] = status.discharges_left

    async def _on_suppression(self, topic: str, payload: Payload) -> None:
        try:
            report = SuppressionReport.model_validate(payload)
        except ValidationError:
            return
        self._discharges[report.target] = report.discharges_left
        await self.decide_and_apply("emergency/suppression")

    async def _on_evacuation(self, topic: str, payload: Payload) -> None:
        try:
            report = EvacuationReport.model_validate(payload)
        except ValidationError:
            return
        info = EvacuationInfo(
            blocks=list(report.blocks),
            avoid_blocks=list(report.avoid_blocks),
            persons_to_evacuate=report.persons_to_evacuate,
            persons_safe=report.persons_safe,
            man_down_ids=list(report.man_down_ids),
        )
        if info != self._evacuation:
            self._evacuation = info
            await self.decide_and_apply("emergency/evacuation")

    async def _on_ack(self, topic: str, payload: Payload) -> None:
        try:
            ack = Ack.model_validate(payload)
        except ValidationError:
            return
        sent = self._sent.pop(ack.cmd_msg_id, None)
        if sent is None:
            return  # not a factory command (e.g. a zone suppression before the escalation)
        now = self.clock.now
        blk = self.blocks[sent.block]
        self.memory.event(now, "ack", f"{sent.kind} {sent.block} {ack.result}")
        if sent.kind == "cutoff":
            if ack.result == AckResult.DONE:
                blk.cutoff = "DONE"
                self.utilities[sent.block] = UtilityState.CUTOFF
            else:
                blk.cutoff = None
            await self._publish_emergency()
        else:
            blk.factory_suppress_ack_at = now
        await self.decide_and_apply("ack")

    async def _on_veto(self, topic: str, payload: Payload) -> None:
        try:
            veto = OperatorVeto.model_validate(payload)
        except ValidationError:
            return
        a4 = self.a4
        if a4 is None or a4.state != RequestState.PENDING:
            return
        if veto.request_id is not None and veto.request_id != a4.request_id:
            return
        if self.clock.now >= a4.deadline_sim_time:
            return
        a4.state = RequestState.VETOED
        self.memory.event(self.clock.now, "a4", f"{a4.request_id} vetoed")
        await self._publish_request()

    async def on_tick(self, now: float) -> None:
        a4 = self.a4
        if a4 is not None and a4.state == RequestState.PENDING and now >= a4.deadline_sim_time:
            await self._execute_a4(now)
        if self._escalated() or (self.a4 is not None and self.a4.state == RequestState.PENDING):
            await self.decide_and_apply("tick")
        await self._publish_status()
        if now - self._last_emergency_time >= self.config.rules.factory.emergency_period_s:
            await self._publish_emergency(force=True)

    # Incident

    async def _sync_incident(self, now: float) -> None:
        escalated = self._escalated()
        if self.incident_id is None and escalated:
            first = min(escalated, key=lambda b: (self.blocks[b].escalation_since or now, b))
            self.incident_id = self.blocks[first].zone_incident or ids.incident_id(first, 0)
            self.memory.event(now, "incident", f"open {self.incident_id}")
        elif self.incident_id is not None and all(
            blk.system_state == SystemState.OBSERVATION for blk in self.blocks.values()
        ):
            self.memory.event(now, "incident", f"close {self.incident_id}")
            self.incident_id = None
            self.evacuate_blocks = []
            self.full_evacuation = False
            self.utilities = {b: UtilityState.ACTIVE for b in self._block_ids}
            self.authority = {b: SuppressionAuthority.ZONE for b in self._block_ids}
            self.psp_called = False
            self.a4 = None
            for blk in self.blocks.values():
                blk.clear_response()
        await self._publish_emergency()

    # Decision

    def context(self) -> FactoryContext:
        blocks: dict[str, FactoryBlock] = {}
        for b in self._block_ids:
            blk = self.blocks[b]
            origin = None
            if blk.fire_origin is not None:
                ref = ids.machine_ref(b, blk.fire_origin)
                origin = FireOriginInfo(
                    machine_id=blk.fire_origin,
                    risk_level=self._machine_level.get(ref, RiskLevel.NORMAL),
                    discharges_left=self._discharges.get(ref, 0),
                )
            blocks[b] = FactoryBlock(
                system_state=blk.system_state,
                zone_risk=blk.zone_risk,
                occupancy=blk.occupancy,
                man_down_ids=list(blk.man_down_ids),
                man_down_since=blk.man_down_since,
                escalation_since=blk.escalation_since,
                fire_origin=origin,
                factory_suppress_issued=blk.factory_suppress_issued,
                factory_suppress_ack_at=blk.factory_suppress_ack_at,
                discharges_left_at_escalation=blk.discharges_left_at_escalation,
                cutoff_issued=blk.cutoff is not None,
                neighbors=list(self.config.topology.blocks[b].neighbors),
            )
        return FactoryContext(
            sim_time=self.clock.now,
            incident_id=self.incident_id,
            blocks=blocks,
            evacuation_mode=self.evacuation_mode,
            evacuate_blocks=list(self.evacuate_blocks),
            utilities=dict(self.utilities),
            suppression_authority=dict(self.authority),
            evacuation=self._evacuation.model_copy() if self._evacuation else None,
            a4_request=self.a4.model_copy() if self.a4 else None,
            factory_rules=self.config.rules.factory,
        )

    async def run_decision(self, trigger: str) -> None:
        now = self.clock.now
        metrics: dict[str, float | None] = {}
        for b, blk in self.blocks.items():
            metrics[f"{b}.zone_risk"] = rank(blk.zone_risk)
            metrics[f"{b}.system_state"] = rank(blk.system_state)
        self.memory.record(now, metrics)
        if not self._escalated():
            return  # calm shortcut: the factory only aggregates
        ctx = self.context()
        started = time.perf_counter()
        proposal: FactoryProposal | None = None
        error: str | None = None
        meta: dict = {}
        try:
            result = await self.decider.decide(ctx, self.memory.view())
            proposal, meta = result.proposal, result.meta
        except DecisionError as exc:
            error = str(exc)
        wall_ms = (time.perf_counter() - started) * 1000.0
        # A slow (LLM) decision runs in the background; drop it if the factory changed meanwhile and decide
        # again. A deterministic decision returns without yielding, so these checks never fire in Stage 1.
        if self.stopped:
            return
        if self._stale(ctx):
            self.request_decision(trigger)
            return
        outcome = (
            check_factory_proposal(ctx, proposal, self._machines)
            if proposal is not None
            else FactoryGuardOutcome()
        )
        summary = ", ".join(
            [f"evacuate {b}" for b in outcome.evacuate_blocks]
            + [f"cutoff {b}" for b in outcome.cutoff_blocks]
            + [f"authority {b}" for b in outcome.take_suppression_authority]
            + [f"suppress {c.block_id}.{c.machine_id}" for c in outcome.commands]
            + (["A4"] if outcome.a4_request is not None else [])
        )
        reason = proposal.reason if proposal else ""
        self.log_decision(trigger, now, f"[{summary}]", wall_ms, meta, error, reason)
        key = (
            tuple(outcome.evacuate_blocks),
            tuple(outcome.cutoff_blocks),
            tuple(outcome.take_suppression_authority),
            tuple((c.block_id, c.machine_id) for c in outcome.commands),
            outcome.a4_request is not None,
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

    def _stale(self, ctx: FactoryContext) -> bool:
        """True if the incident, the A4 request, the evacuation, the utilities or a block state changed since
        the context was built."""
        a4_state = self.a4.state if self.a4 is not None else None
        ctx_a4_state = ctx.a4_request.state if ctx.a4_request is not None else None
        return (
            self.incident_id != ctx.incident_id
            or a4_state != ctx_a4_state
            or self.evacuation_mode != ctx.evacuation_mode
            or self.evacuate_blocks != ctx.evacuate_blocks
            or self.utilities != ctx.utilities
            or any(self.blocks[b].system_state != blk.system_state for b, blk in ctx.blocks.items())
        )

    async def _apply(self, outcome: FactoryGuardOutcome, reason: str, now: float) -> None:
        for b in outcome.evacuate_blocks:
            if b not in self.evacuate_blocks:
                self.evacuate_blocks.append(b)
        for b in outcome.take_suppression_authority:
            self.authority[b] = SuppressionAuthority.FACTORY
        # the authority is published before the factory suppress commands
        await self._publish_emergency()
        for b in outcome.cutoff_blocks:
            await self._cutoff(b, AuthorityLevel.A3, reason)
        for command in outcome.commands:
            await self._suppress(command, reason)
        if outcome.a4_request is not None and self.a4 is None:
            self.a4 = A4RequestInfo(
                request_id=f"A4-{self.incident_id}",
                reason=outcome.a4_request.reason,
                deadline_sim_time=now + self.config.rules.factory.a4_countdown_s,
                state=RequestState.PENDING,
            )
            self.memory.event(now, "a4", f"{self.a4.request_id} requested")
            await self._publish_request()

    async def _execute_a4(self, now: float) -> None:
        """Deadline reached without a veto: full evacuation, cutoff of every block, PSP call (G7)."""
        a4 = self.a4
        if a4 is None:
            return
        a4.state = RequestState.EXECUTED
        self.memory.event(now, "a4", f"{a4.request_id} executed")
        await self._publish_request()
        self.full_evacuation = True
        self.evacuate_blocks = list(self._block_ids)
        self.psp_called = True
        await self._publish_emergency()
        for b in self._block_ids:
            if self.utilities[b] == UtilityState.ACTIVE and self.blocks[b].cutoff is None:
                await self._cutoff(b, AuthorityLevel.A4, f"A4 full evacuation: {a4.reason}")

    # Commands

    def _command(self, authority: AuthorityLevel, reason: str) -> Command:
        return make(
            Command,
            src=self.agent_id,
            sim_time=self.clock.now,
            run_id=self.clock.run_id,
            authority_level=authority,
            params={},
            reason=reason,
            incident_id=self.incident_id,
        )

    async def _cutoff(self, block: str, authority: AuthorityLevel, reason: str) -> None:
        command = self._command(authority, reason)
        self._sent[command.msg_id] = _Sent("cutoff", block)
        self.blocks[block].cutoff = "pending"
        await self.bus.publish(topics.cmd_utilities_cutoff(block), command)

    async def _suppress(self, cmd: FactoryCommand, reason: str) -> None:
        command = self._command(AuthorityLevel.A3, reason)
        self._sent[command.msg_id] = _Sent("suppress", cmd.block_id)
        self.blocks[cmd.block_id].factory_suppress_issued = True
        await self.bus.publish(topics.cmd_machine(cmd.block_id, cmd.machine_id, "suppress"), command)

    # Publishing

    async def _publish_request(self) -> None:
        a4 = self.a4
        if a4 is None:
            return
        await self.publish(
            topics.FACTORY_OPERATOR_REQUEST,
            OperatorRequest,
            request_id=a4.request_id,
            reason=a4.reason,
            deadline_sim_time=a4.deadline_sim_time,
            state=a4.state,
        )

    async def _publish_emergency(self, force: bool = False) -> None:
        key = (
            self.incident_id,
            self.evacuation_mode,
            tuple(self.evacuate_blocks),
            tuple(sorted(self.utilities.items())),
            tuple(sorted(self.authority.items())),
            self.psp_called,
        )
        if not force and key == self._last_emergency_key:
            return
        self._last_emergency_key, self._last_emergency_time = key, self.clock.now
        await self.publish(
            topics.FACTORY_EMERGENCY,
            FactoryEmergency,
            incident_id=self.incident_id,
            evacuation_mode=self.evacuation_mode,
            evacuate_blocks=list(self.evacuate_blocks),
            utilities=dict(self.utilities),
            suppression_authority=dict(self.authority),
            psp_called=self.psp_called,
        )

    async def _publish_status(self) -> None:
        states = {b: self.blocks[b].system_state for b in self._block_ids}
        incidents = [blk.zone_incident for blk in self.blocks.values() if blk.zone_incident is not None]
        await self.publish(
            topics.FACTORY_STATUS,
            FactoryStatus,
            system_state=max_level(*states.values()),
            blocks=states,
            active_incidents=sorted(incidents),
        )
