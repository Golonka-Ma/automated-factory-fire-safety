"""Contexts, proposals and decider protocols of the decision agents (PLAN §2.3, §5.3, §5.4).

Both engines receive exactly these contexts and must return exactly these proposals.
"""

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import Field

from firesafety.agents.memory import MemoryView
from firesafety.common.config import (
    CriticalRules,
    MachineClassRules,
    MachineIndicators,
    OverloadRules,
    ZoneIndicators,
    ZoneRules,
)
from firesafety.common.enums import (
    AckResult,
    FireClass,
    HealthVerdict,
    HvacMode,
    IsolationState,
    MachineClass,
    RiskLevel,
    SuppressionAuthority,
    SuppressionState,
    SystemState,
)
from firesafety.common.envelope import StrictModel
from firesafety.common.messages import MachineFeatures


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
