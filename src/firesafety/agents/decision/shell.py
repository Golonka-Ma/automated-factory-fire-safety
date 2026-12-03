"""Shared mechanics of the decision agents' shells (PLAN §2.3).


* One decision in flight: triggers that arrive meanwhile are coalesced (latest wins) and run once more.
* Decision traces (`trace/<agent_id>`) are published when the decision differs from the previous one,
  when guards rejected something, when the decider failed or called an LLM (`meta["llm"]`), and otherwise
  at least every `trace_period_s`.
"""

import math
from collections.abc import Hashable
from typing import Any

from pydantic import BaseModel

from firesafety.agents.base import BaseAgent
from firesafety.agents.memory import AgentMemory
from firesafety.common import topics
from firesafety.common.clock import SimClock
from firesafety.common.config import AppConfig
from firesafety.common.enums import DecisionEngine
from firesafety.common.messages import DecisionTrace, LlmTraceInfo
from firesafety.common.mqtt import Bus


class DecisionAgent(BaseAgent):
    def __init__(
        self, agent_id: str, bus: Bus, clock: SimClock, config: AppConfig, engine: DecisionEngine
    ) -> None:
        super().__init__(agent_id, bus, clock, config)
        self.engine = engine
        self.memory = AgentMemory(config.rules.memory_s)
        self._busy = False
        self._again: str | None = None
        self._last_trace_key: Hashable = None
        self._last_trace_time = -math.inf

    async def decide_and_apply(self, trigger: str) -> None:
        """Run one decision for `trigger`; coalesce triggers that arrive while a decision is running."""
        if self._busy:
            self._again = trigger
            return
        self._busy = True
        try:
            while True:
                await self.run_decision(trigger)
                if self._again is None:
                    break
                trigger, self._again = self._again, None
        finally:
            self._busy = False

    async def run_decision(self, trigger: str) -> None:
        """Build the context, call the decider, apply the result. Implemented by each shell."""
        raise NotImplementedError

    async def publish_trace(
        self,
        *,
        trigger: str,
        triggered_at: float,
        context: BaseModel,
        proposal: BaseModel | None,
        wall_ms: float,
        key: Hashable,
        rejections: list[str] | None = None,
        error: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> None:
        now = self.clock.now
        rejections = rejections or []
        llm = meta.get("llm") if meta else None
        changed = key != self._last_trace_key
        due = now - self._last_trace_time >= self.config.rules.trace_period_s
        if not (changed or due or rejections or error or llm):
            return
        self._last_trace_key = key
        self._last_trace_time = now
        await self.publish(
            topics.trace(self.agent_id),
            DecisionTrace,
            engine=self.engine,
            trigger=trigger,
            sim_time_triggered=triggered_at,
            sim_time_applied=now,
            wall_ms=wall_ms,
            context=context.model_dump(mode="json"),
            proposal=proposal.model_dump(mode="json") if proposal is not None else None,
            guard_rejections=rejections,
            error=error,
            llm=LlmTraceInfo.model_validate(llm) if llm else None,
        )
