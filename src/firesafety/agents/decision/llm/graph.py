"""Stateless decision graph with per-invocation access to one agent's memory."""

import asyncio
import json
import operator
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Annotated, TypedDict

from httpx import TransportError
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AnyMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, tool
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode, tools_condition
from ollama import ResponseError
from pydantic import BaseModel, Field, ValidationError

from firesafety.agents.decision.contracts import DecisionError
from firesafety.agents.memory import MemoryView
from firesafety.common.config import LlmConfig

WindowSeconds = Annotated[float, Field(gt=0, allow_inf_nan=False)]
# UTF-8 bytes conservatively bound the token count without needing the model's tokenizer.
TOOL_BYTE_LIMIT = 200


@tool
async def get_history(metric: str, window_s: WindowSeconds, config: RunnableConfig) -> str:
    """Return first, last, min, max, slope_per_min and n for a metric over recent simulation seconds."""
    memory: MemoryView = config["configurable"]["memory"]
    summary = memory.summary(metric, window_s)
    if "error" in summary:
        return summary["error"].encode()[:TOOL_BYTE_LIMIT].decode(errors="ignore")
    numbers = {key: round(value, 6) if isinstance(value, float) else value for key, value in summary.items()}
    return json.dumps(numbers, separators=(",", ":"))


@tool
async def get_events(window_s: WindowSeconds, config: RunnableConfig) -> str:
    """Return the most recent events that fit, in chronological order."""
    memory: MemoryView = config["configurable"]["memory"]
    lines: list[str] = []
    remaining = TOOL_BYTE_LIMIT
    for event in reversed(memory.events(window_s)):
        line = f"{event['t']:g} {event['kind']}: {event['detail']}".encode()
        if lines and len(line) > remaining:
            break
        lines.append(line[:remaining].decode(errors="ignore"))
        remaining -= len(line) + 1
        if remaining <= 0:
            break
    return "\n".join(reversed(lines)) or "No events."


TOOLS = (get_history, get_events)


class DecisionState(TypedDict, total=False):
    context: BaseModel
    messages: Annotated[list[AnyMessage], add_messages]
    tool_rounds: int
    attempts: int
    proposal: BaseModel | None
    error: str | None
    input_tokens: Annotated[int, operator.add]
    output_tokens: Annotated[int, operator.add]


def _tokens(message) -> dict[str, int]:
    usage = message.usage_metadata or {}
    return {key: usage.get(key, 0) for key in ("input_tokens", "output_tokens")}


def build_decision_graph(
    model: BaseChatModel,
    proposal_model: type[BaseModel],
    system_prompt: str,
    render_context: Callable,
    *,
    tools: Sequence[BaseTool] = TOOLS,
    max_tool_rounds: int = 3,
    max_attempts: int = 2,
):
    structured = model.with_structured_output(proposal_model, method="json_schema", include_raw=True)

    def prepare(state: DecisionState) -> dict:
        return {
            "messages": [SystemMessage(system_prompt), HumanMessage(render_context(state["context"]))],
            "attempts": 0,
            "tool_rounds": 0,
        }

    async def decide(state: DecisionState) -> dict:
        instruction = HumanMessage("Give the final decision using the supplied JSON schema.")
        messages = [*state["messages"], instruction]
        result = await structured.ainvoke(messages)
        raw = result["raw"]
        update = {"attempts": state["attempts"] + 1, **_tokens(raw)}
        error = result["parsing_error"]
        if error is None:
            try:
                proposal = proposal_model.model_validate(result["parsed"])
            except ValidationError as exc:
                error = exc
            else:
                return {**update, "proposal": proposal, "error": None}
        return {**update, "proposal": None, "error": str(error), "messages": [raw]}

    def after_decide(state: DecisionState) -> str:
        return END if state["proposal"] is not None or state["attempts"] >= max_attempts else "repair"

    def repair(state: DecisionState) -> dict:
        correction = HumanMessage(f"Correct your previous answer. Validation error: {state['error']}")
        return {"messages": [correction]}

    graph = StateGraph(DecisionState)
    graph.add_node("prepare", prepare)
    graph.add_node("decide", decide)
    graph.add_node("repair", repair)
    graph.add_edge(START, "prepare")
    graph.add_conditional_edges("decide", after_decide, [END, "repair"])
    graph.add_edge("repair", "decide")

    if tools and max_tool_rounds > 0:
        investigator = model.bind_tools(tools)

        async def investigate(state: DecisionState) -> dict:
            reply = await investigator.ainvoke(state["messages"])
            return {
                "messages": [reply],
                "tool_rounds": state["tool_rounds"] + int(bool(reply.tool_calls)),
                **_tokens(reply),
            }

        def after_tools(state: DecisionState) -> str:
            return "decide" if state["tool_rounds"] >= max_tool_rounds else "investigate"

        graph.add_node("investigate", investigate)
        graph.add_node("tools", ToolNode(tools))
        graph.add_edge("prepare", "investigate")
        graph.add_conditional_edges("investigate", tools_condition, {"tools": "tools", END: "decide"})
        graph.add_conditional_edges("tools", after_tools, ["decide", "investigate"])
    else:
        graph.add_edge("prepare", "decide")
    return graph.compile()


@dataclass(frozen=True)
class GraphDecision:
    proposal: BaseModel
    input_tokens: int
    output_tokens: int
    tool_rounds: int
    retries: int


async def run_decision_graph(
    graph, context: BaseModel, memory: MemoryView, cfg: LlmConfig, semaphore: asyncio.Semaphore
) -> GraphDecision:
    config: RunnableConfig = {"recursion_limit": cfg.recursion_limit, "configurable": {"memory": memory}}
    async with semaphore:
        try:
            async with asyncio.timeout(cfg.timeout_s):
                state = await graph.ainvoke({"context": context}, config=config)
        except TimeoutError as exc:
            raise DecisionError(f"Decision timed out after {cfg.timeout_s:g} s") from exc
        except (GraphRecursionError, ResponseError, TransportError, ConnectionError) as exc:
            raise DecisionError(str(exc)) from exc
    if state["proposal"] is None:
        raise DecisionError(state["error"] or "No valid proposal")
    return GraphDecision(
        proposal=state["proposal"],
        input_tokens=state["input_tokens"],
        output_tokens=state["output_tokens"],
        tool_rounds=state["tool_rounds"],
        retries=state["attempts"] - 1,
    )
