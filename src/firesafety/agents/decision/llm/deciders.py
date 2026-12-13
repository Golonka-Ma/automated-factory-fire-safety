"""LangGraph adapter for the zone proposal contract."""

import asyncio

from langchain_core.language_models import BaseChatModel
from langchain_ollama import ChatOllama

from firesafety.agents.decision.contracts import DecisionResult, ZoneContext, ZoneProposal
from firesafety.agents.decision.llm.graph import TOOLS, build_decision_graph, run_decision_graph
from firesafety.agents.decision.llm.prompts import load_prompt
from firesafety.agents.decision.llm.render import render_zone_context
from firesafety.agents.memory import MemoryView
from firesafety.common.config import AppConfig, LlmConfig
from firesafety.common.messages import LlmTraceInfo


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


class LangGraphZoneDecider:
    def __init__(
        self,
        app_config: AppConfig,
        llm_config: LlmConfig,
        *,
        model: BaseChatModel | None = None,
        semaphore: asyncio.Semaphore | None = None,
    ) -> None:
        self.config = llm_config
        self.semaphore = semaphore if semaphore is not None else asyncio.Semaphore(llm_config.max_concurrency)
        prompt, self.prompt_hash = load_prompt("zone", app_config.rules)
        self.graph = build_decision_graph(
            model if model is not None else make_chat_model(llm_config),
            ZoneProposal,
            prompt,
            render_zone_context,
            tools=TOOLS if llm_config.tools else (),
            max_tool_rounds=llm_config.max_tool_rounds,
            max_attempts=llm_config.max_attempts,
        )

    async def decide(self, ctx: ZoneContext, mem: MemoryView) -> DecisionResult[ZoneProposal]:
        decision = await run_decision_graph(self.graph, ctx, mem, self.config, self.semaphore)
        info = LlmTraceInfo(
            model=self.config.model,
            prompt_hash=self.prompt_hash,
            input_tokens=decision.input_tokens,
            output_tokens=decision.output_tokens,
            tool_rounds=decision.tool_rounds,
            retries=decision.retries,
        )
        return DecisionResult(ZoneProposal.model_validate(decision.proposal), {"llm": info.model_dump()})
