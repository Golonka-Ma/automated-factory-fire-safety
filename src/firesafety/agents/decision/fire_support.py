"""Fire Support Agent shell (PLAN §5.8): computes every fact of the fire-brigade brief.

The decider only writes the `origin_and_spread` text. A brief is published when `factory/emergency`
reports `psp_called`, then at most every `fire_support.brief_period_s` when any fact changed.
"""

import logging
import math
import time
from typing import Any

from pydantic import ValidationError

from firesafety.agents.decision.contracts import (
    DecisionError,
    FireSupportContext,
    FireSupportDecider,
    FireSupportProposal,
)
from firesafety.agents.decision.shell import DecisionAgent
from firesafety.common import ids, topics
from firesafety.common.clock import SimClock
from firesafety.common.config import AppConfig
from firesafety.common.enums import (
    DecisionEngine,
    FireClass,
    IsolationState,
    RiskLevel,
    SuppressionState,
    SystemState,
    UtilityState,
    at_least,
)
from firesafety.common.messages import (
    Brief,
    BriefOrigin,
    EvacuationReport,
    FactoryEmergency,
    MachineStatus,
    SuppressionReport,
    SuppressionSummaryItem,
    ZoneStatus,
)
from firesafety.common.mqtt import Bus, Payload

log = logging.getLogger(__name__)


class FireSupportAgent(DecisionAgent):
    def __init__(
        self,
        decider: FireSupportDecider,
        bus: Bus,
        clock: SimClock,
        config: AppConfig,
        engine: DecisionEngine,
    ) -> None:
        super().__init__(ids.FIRE_SUPPORT, bus, clock, config, engine)
        self.decider = decider
        self._block_ids = sorted(config.topology.blocks)
        self._emergency: FactoryEmergency | None = None
        self._zones: dict[str, ZoneStatus] = {}
        self._machines: dict[str, MachineStatus] = {}
        self._fire_class: dict[str, FireClass] = {}
        self._evacuation: EvacuationReport | None = None
        self._reset_incident()

    def _reset_incident(self) -> None:
        self._suppression: dict[str, SuppressionSummaryItem] = {}
        self._first_escalated: str | None = None
        self._detected_at: dict[str, float] = {}
        self._fire_origin: dict[str, str] = {}
        self._last_facts: dict[str, Any] | None = None
        self._last_brief_at = -math.inf

    @property
    def psp_called(self) -> bool:
        return self._emergency is not None and self._emergency.psp_called

    # Subscriptions

    async def setup(self) -> None:
        await self.subscribe(topics.FACTORY_EMERGENCY, self._on_emergency)
        await self.subscribe(topics.BLOCK_STATUS_ALL, self._on_zone_status)
        await self.subscribe(topics.MACHINE_STATUS_ALL, self._on_machine_status)
        await self.subscribe(topics.EMERGENCY_SUPPRESSION, self._on_suppression)
        await self.subscribe(topics.EMERGENCY_EVACUATION, self._on_evacuation)

    async def _on_emergency(self, topic: str, payload: Payload) -> None:
        try:
            emergency = FactoryEmergency.model_validate(payload)
        except ValidationError:
            return
        called_before = self.psp_called
        closed = self._emergency is not None and self._emergency.incident_id is not None
        self._emergency = emergency
        if closed and emergency.incident_id is None:
            self._reset_incident()
        if emergency.psp_called and not called_before:
            await self.decide_and_apply("psp_called")

    async def _on_zone_status(self, topic: str, payload: Payload) -> None:
        try:
            status = ZoneStatus.model_validate(payload)
        except ValidationError:
            return
        block = topics.parse(topic).block or ""
        self._zones[block] = status
        if status.system_state == SystemState.ESCALATION and self._first_escalated is None:
            self._first_escalated = block
        if status.fire_detected and block not in self._detected_at:
            self._detected_at[block] = self.clock.now
        if status.fire_origin is not None:
            self._fire_origin[block] = status.fire_origin.machine_id

    async def _on_machine_status(self, topic: str, payload: Payload) -> None:
        try:
            status = MachineStatus.model_validate(payload)
        except ValidationError:
            return
        info = topics.parse(topic)
        ref = ids.machine_ref(info.block or "", info.machine or "")
        self._machines[ref] = status
        if status.fire_class_hint is not None:
            self._fire_class[ref] = status.fire_class_hint

    async def _on_suppression(self, topic: str, payload: Payload) -> None:
        try:
            report = SuppressionReport.model_validate(payload)
        except ValidationError:
            return
        if report.suppression_state != SuppressionState.DISCHARGED:
            return
        previous = self._suppression.get(report.target)
        self._suppression[report.target] = SuppressionSummaryItem(
            machine=report.target,
            agent=report.agent,
            discharges_used=(previous.discharges_used if previous else 0) + 1,
            discharges_left=report.discharges_left,
        )

    async def _on_evacuation(self, topic: str, payload: Payload) -> None:
        try:
            self._evacuation = EvacuationReport.model_validate(payload)
        except ValidationError:
            return

    async def on_tick(self, now: float) -> None:
        if self.psp_called and now - self._last_brief_at >= self.config.rules.fire_support.brief_period_s:
            await self.decide_and_apply("tick")

    # Facts

    def context(self) -> FireSupportContext | None:
        """All brief facts (PLAN §5.8); None while there is no factory incident."""
        emergency = self._emergency
        if emergency is None or emergency.incident_id is None:
            return None
        topo = self.config.topology
        block = self._first_escalated or (emergency.evacuate_blocks or self._block_ids)[0]
        machine = self._fire_origin.get(block)
        fire_class = self._fire_class.get(ids.machine_ref(block, machine)) if machine else None
        affected = [
            b
            for b in self._block_ids
            if b in self._zones and at_least(self._zones[b].zone_risk, RiskLevel.WARNING)
        ]
        evacuation = self._evacuation
        missing = max(0, evacuation.persons_to_evacuate - evacuation.persons_safe) if evacuation else 0
        man_down = sorted({w for status in self._zones.values() for w in status.man_down_ids})
        energized: list[str] = []
        for b in affected:
            for m in sorted(topo.blocks[b].machines):
                status = self._machines.get(ids.machine_ref(b, m))
                if status is None or status.isolation_state != IsolationState.ISOLATED:
                    energized.append(ids.machine_ref(b, m))
        energized += [b for b in affected if emergency.utilities.get(b) != UtilityState.CUTOFF]
        return FireSupportContext(
            incident_id=emergency.incident_id,
            sim_time=self.clock.now,
            origin=BriefOrigin(block=block, machine=machine, fire_class=fire_class),
            detected_at=self._detected_at.get(block),
            affected_blocks=affected,
            missing_persons_count=missing,
            man_down_ids=man_down,
            energized_circuits=energized,
            hazmat_inventory=[f"{b}: {item}" for b in affected for item in topo.blocks[b].hazmat],
            suppression_summary=[self._suppression[ref] for ref in sorted(self._suppression)],
        )

    # Decision

    async def run_decision(self, trigger: str) -> None:
        ctx = self.context()
        if ctx is None or not self.psp_called:
            return
        facts = ctx.model_dump(mode="json", exclude={"sim_time"})
        if facts == self._last_facts:
            return
        now = self.clock.now
        started = time.perf_counter()
        proposal: FireSupportProposal | None = None
        error: str | None = None
        meta: dict = {}
        try:
            result = await self.decider.decide(ctx, self.memory.view())
            proposal, meta = result.proposal, result.meta
        except DecisionError as exc:
            error = str(exc)
        wall_ms = (time.perf_counter() - started) * 1000.0
        if self.stopped:
            return  # a slow (LLM) decision outlived its run
        current = self._emergency
        if current is None or current.incident_id != ctx.incident_id or not self.psp_called:
            return  # the incident changed during the decision; its next trigger decides again
        text = proposal.origin_and_spread if proposal else ""
        self.log_decision(trigger, now, "brief", wall_ms, meta, error, text)
        await self.publish_trace(
            trigger=trigger,
            triggered_at=now,
            context=ctx,
            proposal=proposal,
            wall_ms=wall_ms,
            key=proposal.origin_and_spread if proposal else None,
            error=error,
            meta=meta,
        )
        if proposal is None:
            return
        self._last_facts, self._last_brief_at = facts, now
        await self.publish(
            topics.factory_brief(ctx.incident_id),
            Brief,
            origin_and_spread=proposal.origin_and_spread,
            origin=ctx.origin,
            affected_blocks=ctx.affected_blocks,
            missing_persons_count=ctx.missing_persons_count,
            man_down_ids=ctx.man_down_ids,
            energized_circuits=ctx.energized_circuits,
            hazmat_inventory=ctx.hazmat_inventory,
            suppression_summary=ctx.suppression_summary,
        )
