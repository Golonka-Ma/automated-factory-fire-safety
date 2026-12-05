"""Contexts, proposals and decider protocols of the decision agents (PLAN §2.3, §5.3–§5.5, §5.8).

Both engines receive exactly these contexts and must return exactly these proposals.
"""

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import Field

from firesafety.agents.memory import MemoryView
from firesafety.common.config import (
    CriticalRules,
    FactoryRules,
    MachineClassRules,
    MachineIndicators,
    OverloadRules,
    ZoneIndicators,
    ZoneRules,
)
from firesafety.common.enums import (
    AckResult,
    EvacuationMode,
    FireClass,
    HealthVerdict,
    HvacMode,
    IsolationState,
    MachineClass,
    RequestState,
    RiskLevel,
    SuppressionAuthority,
    SuppressionState,
    SystemState,
    UtilityState,
)
from firesafety.common.envelope import StrictModel
from firesafety.common.messages import BriefOrigin, MachineFeatures, SuppressionSummaryItem


class DecisionError(Exception):
    """The decider could not produce a valid proposal (e.g. LLM timeout); the shell keeps its state."""


@dataclass
class DecisionResult[P]:
    proposal: P
    meta: dict[str, Any] = field(default_factory=dict)


# Machine


class NodeTrust(StrictModel):
    verdict: HealthVerdict
    quality: float


class MachineContext(StrictModel):
    block_id: str
    machine_id: str
    machine_class: MachineClass
    sim_time: float
    features: MachineFeatures
    class_rules: MachineClassRules
    indicators: MachineIndicators
    critical: CriticalRules
    overload: OverloadRules
    nodes: dict[str, NodeTrust]
    published_level: RiskLevel
    level_since: float
    warning_episode_start: float | None
    warning_episode_e_max: float
    isolation_state: IsolationState
    derate_percent: int
    suppression_state: SuppressionState


class MachineProposal(StrictModel):
    risk_level: RiskLevel
    fire_class_hint: FireClass | None = None
    notice_groups: list[str] = Field(default_factory=list)
    warning_groups: list[str] = Field(default_factory=list)
    critical_reasons: list[str] = Field(default_factory=list)
    reason: str


class MachineDecider(Protocol):
    async def decide(self, ctx: MachineContext, mem: MemoryView) -> DecisionResult[MachineProposal]: ...


# Zone


ZoneActionName = Literal["derate", "isolate", "suppress", "hvac_mode"]
ActionResult = Literal["pending", "DONE", "REJECTED", "FAILED"]


class MachineSummary(StrictModel):
    risk_level: RiskLevel
    level_since: float
    risk_score: int
    fire_class_hint: FireClass | None
    isolation_state: IsolationState
    derate_percent: int
    suppression_state: SuppressionState
    discharges_left: int
    confirmation: list[str]


class ZoneSensorSummary(StrictModel):
    co: float | None
    h2: float | None
    smoke: float | None
    level: RiskLevel


class ZoneTimers(StrictModel):
    zone_risk_le_notice_since: float | None
    critical_since: dict[str, float]
    first_response_at: dict[str, float]


class ZoneActionInfo(StrictModel):
    action: ZoneActionName | Literal["reset"]
    machine_id: str | None
    percent: int | None = None
    mode: HvacMode | None = None
    result: ActionResult
    sim_time: float


class ZoneContext(StrictModel):
    block_id: str
    sim_time: float
    system_state: SystemState
    state_since: float
    incident_id: str | None
    machines: dict[str, MachineSummary]
    zone_sensors: ZoneSensorSummary
    zone_sources: list[str]
    zone_risk: RiskLevel
    timers: ZoneTimers
    occupancy: int
    man_down_ids: list[str]
    hvac_mode: HvacMode
    actions: list[ZoneActionInfo]
    suppression_authority: SuppressionAuthority
    zone_rules: ZoneRules
    zone_indicators: ZoneIndicators

    def issued(
        self, action: ZoneActionName, machine_id: str | None = None, mode: HvacMode | None = None
    ) -> bool:
        """True if the incident already has this command pending or DONE."""
        return any(
            a.action == action
            and a.machine_id == machine_id
            and (mode is None or a.mode == mode)
            and a.result in ("pending", AckResult.DONE.value)
            for a in self.actions
        )


class ZoneCommand(StrictModel):
    action: ZoneActionName
    machine_id: str | None = None
    percent: int | None = Field(default=None, gt=0, le=100)
    mode: HvacMode | None = None


class ZoneProposal(StrictModel):
    next_state: SystemState
    commands: list[ZoneCommand] = Field(default_factory=list)
    reason: str


class ZoneDecider(Protocol):
    async def decide(self, ctx: ZoneContext, mem: MemoryView) -> DecisionResult[ZoneProposal]: ...


# Factory


class FireOriginInfo(StrictModel):
    machine_id: str
    risk_level: RiskLevel
    discharges_left: int


class FactoryBlock(StrictModel):
    system_state: SystemState
    zone_risk: RiskLevel
    occupancy: int
    man_down_ids: list[str]
    man_down_since: float | None
    escalation_since: float | None
    fire_origin: FireOriginInfo | None
    factory_suppress_issued: bool
    factory_suppress_ack_at: float | None
    discharges_left_at_escalation: int | None
    cutoff_issued: bool
    neighbors: list[str]


class EvacuationInfo(StrictModel):
    blocks: list[str]
    avoid_blocks: list[str]
    persons_to_evacuate: int
    persons_safe: int
    man_down_ids: list[str]


class A4RequestInfo(StrictModel):
    request_id: str
    reason: str
    deadline_sim_time: float
    state: RequestState


class FactoryContext(StrictModel):
    sim_time: float
    incident_id: str | None
    blocks: dict[str, FactoryBlock]
    evacuation_mode: EvacuationMode
    evacuate_blocks: list[str]
    utilities: dict[str, UtilityState]
    suppression_authority: dict[str, SuppressionAuthority]
    evacuation: EvacuationInfo | None
    a4_request: A4RequestInfo | None
    factory_rules: FactoryRules


class FactoryCommand(StrictModel):
    action: Literal["suppress"] = "suppress"
    block_id: str
    machine_id: str


class A4Proposal(StrictModel):
    reason: str


class FactoryProposal(StrictModel):
    evacuate_blocks: list[str] = Field(default_factory=list)
    cutoff_blocks: list[str] = Field(default_factory=list)
    take_suppression_authority: list[str] = Field(default_factory=list)
    commands: list[FactoryCommand] = Field(default_factory=list)
    a4_request: A4Proposal | None = None
    reason: str


class FactoryDecider(Protocol):
    async def decide(self, ctx: FactoryContext, mem: MemoryView) -> DecisionResult[FactoryProposal]: ...


# Fire support


class FireSupportContext(StrictModel):
    """All facts of the brief (PLAN §5.8); computed by the shell."""

    incident_id: str
    sim_time: float
    origin: BriefOrigin
    detected_at: float | None
    affected_blocks: list[str]
    missing_persons_count: int
    man_down_ids: list[str]
    energized_circuits: list[str]
    hazmat_inventory: list[str]
    suppression_summary: list[SuppressionSummaryItem]


class FireSupportProposal(StrictModel):
    origin_and_spread: str


class FireSupportDecider(Protocol):
    async def decide(
        self, ctx: FireSupportContext, mem: MemoryView
    ) -> DecisionResult[FireSupportProposal]: ...
