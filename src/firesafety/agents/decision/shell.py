"""Shared mechanics of the decision agents' shells (PLAN §2.3).

* One decision in flight: triggers that arrive meanwhile are coalesced (latest wins) and run once more.
* Deterministic decisions run inline in the MQTT handler (Stage 1 behavior). LangGraph decisions take
  seconds, so they run in a background task: the handler returns at once, the runtime keeps receiving
  messages, and triggers that arrive during the decision are coalesced. `stop()` cancels a running decision
  (new run, shutdown).
* Decision traces (`trace/<agent_id>`) are published when the decision differs from the previous one,
  when guards rejected something, when the decider failed or called an LLM (`meta["llm"]`), and otherwise
  at least every `trace_period_s`.
"""

import asyncio
import contextlib
import logging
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

log = logging.getLogger(__name__)


class DecisionAgent(BaseAgent):
    def __init__(
        self, agent_id: str, bus: Bus, clock: SimClock, config: AppConfig, engine: DecisionEngine
    ) -> None:
        super().__init__(agent_id, bus, clock, config)
        self.engine = engine
        self.memory = AgentMemory(config.rules.memory_s)
        self.stopped = False
        self._busy = False
        self._again: str | None = None
        self._task: asyncio.Task[None] | None = None
        self._last_trace_key: Hashable = None
        self._last_trace_time = -math.inf

    async def decide_and_apply(self, trigger: str) -> None:
        """Run one decision for `trigger`; coalesce triggers that arrive while a decision is running."""
        if self.stopped:
            return
        if self._busy:
            self._again = trigger
            return
        self._busy = True
        if self.engine == DecisionEngine.LANGGRAPH:
            self._task = asyncio.create_task(self._background(trigger), name=f"decide-{self.agent_id}")
            return
        await self._decide_loop(trigger)

    def request_decision(self, trigger: str) -> None:
        """Ask for one more decision after the running one (e.g. its proposal became stale)."""
        if self._again is None:
            self._again = trigger

    async def _decide_loop(self, trigger: str) -> None:
        try:
            while True:
                await self.run_decision(trigger)
                if self._again is None or self.stopped:
                    break
                trigger, self._again = self._again, None
        finally:
            self._busy = False

    async def _background(self, trigger: str) -> None:
        try:
            await self._decide_loop(trigger)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("decision of %s failed", self.agent_id)

    async def stop(self) -> None:
        """Drop pending triggers and cancel a running background decision."""
        self.stopped = True
        self._again = None
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    async def run_decision(self, trigger: str) -> None:
        """Build the context, call the decider, apply the result. Implemented by each shell."""
        raise NotImplementedError

    def log_decision(
        self,
        trigger: str,
        triggered_at: float,
        summary: str,
        wall_ms: float,
        meta: dict[str, Any],
        error: str | None,
        reason: str,
    ) -> None:
        """One INFO line per LLM decision or decider error in the runtime log (silent for Stage 1)."""
        if not (meta.get("llm") or error):
            return
        tail = f" error: {error}" if error else f" | {reason}"
        seconds = wall_ms / 1000
        log.info("%s t=%.0f %s -> %s %.1f s%s", self.agent_id, triggered_at, trigger, summary, seconds, tail)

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
