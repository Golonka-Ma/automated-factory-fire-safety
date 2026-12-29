"""LangGraph deciders of the four decision agents (PLAN §7.3).

Every decider returns the same proposal model as its deterministic counterpart. One graph is compiled per
agent type; the memory of the deciding agent is passed on every call. All deciders of a runtime share one
semaphore (`max_concurrency`, PLAN §7.6).
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_ollama import ChatOllama
from pydantic import BaseModel

from firesafety.agents.decision.contracts import (
    DecisionResult,
    FactoryContext,
    FactoryProposal,
    FireSupportContext,
    FireSupportProposal,
    MachineContext,
    MachineProposal,
    ZoneContext,
    ZoneProposal,
)
from firesafety.agents.decision.deterministic.factory import decide_factory
from firesafety.agents.decision.deterministic.fire_support import brief_text
from firesafety.agents.decision.deterministic.machine import decide_machine
from firesafety.agents.decision.deterministic.zone import decide_zone
from firesafety.agents.decision.llm.graph import TOOLS, build_decision_graph, run_decision_graph
from firesafety.agents.decision.llm.oracle import ORACLE_MODEL, oracle_model
from firesafety.agents.decision.llm.prompts import load_prompt
from firesafety.agents.decision.llm.render import (
    render_factory_context,
    render_fire_support_context,
    render_json,
    render_machine_context,
    render_zone_context,
)
from firesafety.agents.memory import MemoryView
from firesafety.common.config import AppConfig, LlmConfig
from firesafety.common.messages import LlmTraceInfo


@dataclass(frozen=True)
class AgentSpec:
    context: type[BaseModel]
    proposal: type[BaseModel]
    render: Callable[[Any], str]
    deterministic: Callable[[Any], BaseModel]  # answers of the test-only oracle provider (D36)


def _brief(ctx: FireSupportContext) -> FireSupportProposal:
    return FireSupportProposal(origin_and_spread=brief_text(ctx))


SPECS: dict[str, AgentSpec] = {
    "machine": AgentSpec(MachineContext, MachineProposal, render_machine_context, decide_machine),
    "zone": AgentSpec(ZoneContext, ZoneProposal, render_zone_context, decide_zone),
    "factory": AgentSpec(FactoryContext, FactoryProposal, render_factory_context, decide_factory),
    "fire_support": AgentSpec(FireSupportContext, FireSupportProposal, render_fire_support_context, _brief),
}


def make_chat_model(config: LlmConfig) -> ChatOllama:
    return ChatOllama(
        model=config.model,
        base_url=config.base_url,
        temperature=config.temperature,
        seed=config.seed,
        num_ctx=config.num_ctx,
        num_predict=config.num_predict,
        keep_alive=config.keep_alive,
    )


class LangGraphDecider:
    def __init__(
        self,
        agent_type: str,
        app_config: AppConfig,
        llm_config: LlmConfig,
        *,
        model: BaseChatModel | None = None,
        semaphore: asyncio.Semaphore | None = None,
    ) -> None:
        spec = SPECS[agent_type]
        self.agent_type = agent_type
        self.config = llm_config
        self.proposal_model = spec.proposal
        self.semaphore = semaphore if semaphore is not None else asyncio.Semaphore(llm_config.max_concurrency)
        prompt, self.prompt_hash = load_prompt(agent_type, app_config.rules)
        oracle = llm_config.provider == "oracle"
        if model is None:
            model = oracle_model(spec.context, spec.deterministic) if oracle else make_chat_model(llm_config)
        self.model_name = ORACLE_MODEL if oracle else llm_config.model
        self.graph = build_decision_graph(
            model,
            spec.proposal,
            prompt,
            render_json if oracle else spec.render,
            tools=TOOLS if llm_config.tools else (),
            max_tool_rounds=llm_config.max_tool_rounds,
            max_attempts=llm_config.max_attempts,
        )

    async def decide(self, ctx: Any, mem: MemoryView) -> DecisionResult[Any]:
        decision = await run_decision_graph(self.graph, ctx, mem, self.config, self.semaphore)
        info = LlmTraceInfo(
            model=self.model_name,
            prompt_hash=self.prompt_hash,
            input_tokens=decision.input_tokens,
            output_tokens=decision.output_tokens,
            tool_rounds=decision.tool_rounds,
            retries=decision.retries,
        )
        proposal = self.proposal_model.model_validate(decision.proposal)
        return DecisionResult(proposal, {"llm": info.model_dump()})


class LangGraphZoneDecider(LangGraphDecider):
    """The zone decider (kept as a name for existing callers)."""

    def __init__(
        self,
        app_config: AppConfig,
        llm_config: LlmConfig,
        *,
        model: BaseChatModel | None = None,
        semaphore: asyncio.Semaphore | None = None,
    ) -> None:
        super().__init__("zone", app_config, llm_config, model=model, semaphore=semaphore)
