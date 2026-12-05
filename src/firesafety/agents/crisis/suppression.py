"""Suppression Agent (PLAN §5.6): arbitrates `cmd/.../suppress` and actuates the units through `act/`.

* Zone commands are rejected while the factory holds the suppression authority of the block.
* An empty unit fails the command (`agent_depleted`).
* Otherwise `act/block/<b>/machine/<m>/discharge` goes to the mock PLC; its ack completes the command
  (timeout `suppression.ack_timeout_s`) and an `emergency/suppression` report is published.
"""

import logging
from dataclasses import dataclass

from pydantic import ValidationError

from firesafety.agents.base import BaseAgent
from firesafety.common import ids, topics
from firesafety.common.clock import SimClock
from firesafety.common.config import AppConfig
from firesafety.common.enums import AckResult, SuppressionAgentKind, SuppressionAuthority, SuppressionState
from firesafety.common.envelope import make
from firesafety.common.messages import Ack, Command, FactoryEmergency, SuppressionReport
from firesafety.common.mqtt import Bus, Payload

log = logging.getLogger(__name__)


@dataclass
class _Pending:
    cmd_topic: str
    command: Command
    target: str
    sent_at: float


@dataclass
class _Unit:
    agent: SuppressionAgentKind
    discharges_left: int


class SuppressionAgent(BaseAgent):
    def __init__(self, bus: Bus, clock: SimClock, config: AppConfig) -> None:
        super().__init__(ids.SUPPRESSION, bus, clock, config)
        topo = config.topology
        self._units = {
            ref.ref: _Unit(ref.suppression, topo.suppression_units[ref.suppression].discharges)
            for ref in topo.machines()
        }
        self._authority: dict[str, SuppressionAuthority] = {}
        self._pending: dict[str, _Pending] = {}

    async def setup(self) -> None:
        await self.subscribe(topics.CMD_SUPPRESS_ALL, self._on_suppress)
        await self.subscribe(topics.FACTORY_EMERGENCY, self._on_emergency)
        await self.subscribe(topics.ACK_ACT_ALL, self._on_act_ack)

    async def _on_emergency(self, topic: str, payload: Payload) -> None:
        try:
            emergency = FactoryEmergency.model_validate(payload)
        except ValidationError:
            return
        self._authority = dict(emergency.suppression_authority)

    async def _ack(self, cmd_topic: str, command: Command, result: AckResult, detail: str) -> None:
        await self.publish(
            topics.ack_for(cmd_topic), Ack, cmd_msg_id=command.msg_id, result=result, detail=detail
        )

    async def _on_suppress(self, topic: str, payload: Payload) -> None:
        try:
            command = Command.model_validate(payload)
        except ValidationError:
            return
        info = topics.parse(topic)
        block, machine = info.block or "", info.machine or ""
        target = ids.machine_ref(block, machine)
        unit = self._units.get(target)
        if unit is None:
            await self._ack(topic, command, AckResult.REJECTED, f"unknown machine {target}")
            return
        authority = self._authority.get(block, SuppressionAuthority.ZONE)
        if authority == SuppressionAuthority.FACTORY and command.src != ids.FACTORY:
            await self._ack(topic, command, AckResult.REJECTED, "factory_priority")
            return
        if unit.discharges_left <= 0:
            await self._ack(topic, command, AckResult.FAILED, "agent_depleted")
            return
        act = make(
            Command,
            src=self.agent_id,
            sim_time=self.clock.now,
            run_id=self.clock.run_id,
            authority_level=command.authority_level,
            params={"agent": unit.agent.value},
            reason=f"{command.reason} (ordered by {command.src})",
            incident_id=command.incident_id,
        )
        self._pending[act.msg_id] = _Pending(topic, command, target, self.clock.now)
        await self.bus.publish(topics.act_discharge(block, machine), act)

    async def _on_act_ack(self, topic: str, payload: Payload) -> None:
        try:
            ack = Ack.model_validate(payload)
        except ValidationError:
            return
        pending = self._pending.pop(ack.cmd_msg_id, None)
        if pending is None:
            return
        unit = self._units[pending.target]
        if ack.result == AckResult.DONE:
            unit.discharges_left = max(0, unit.discharges_left - 1)
            await self._ack(pending.cmd_topic, pending.command, AckResult.DONE, ack.detail)
            await self._report(pending, SuppressionState.DISCHARGED)
        else:
            detail = ack.detail or str(ack.result)
            await self._ack(pending.cmd_topic, pending.command, AckResult.FAILED, detail)
            await self._report(pending, SuppressionState.FAULT)

    async def _report(self, pending: _Pending, state: SuppressionState) -> None:
        unit = self._units[pending.target]
        await self.publish(
            topics.EMERGENCY_SUPPRESSION,
            SuppressionReport,
            target=pending.target,
            ordered_by=pending.command.src,
            agent=unit.agent,
            suppression_state=state,
            discharges_left=unit.discharges_left,
        )

    async def on_tick(self, now: float) -> None:
        timeout = self.config.rules.suppression.ack_timeout_s
        for msg_id, pending in list(self._pending.items()):
            if now - pending.sent_at >= timeout:
                del self._pending[msg_id]
                await self._ack(pending.cmd_topic, pending.command, AckResult.FAILED, "timeout")
                await self._report(pending, SuppressionState.FAULT)
