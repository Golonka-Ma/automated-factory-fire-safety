"""Pydantic models of every MQTT payload (docs/MQTT_CONTRACTS.md §3 and §5).

Every payload starts with the envelope (`Envelope` / `Measurement`). Nested parts derive from `StrictModel`.
Machines referenced outside their own topic use `<block>.<machine>` (e.g. `B1.SZ-07`); block-level targets
use the block id.
"""

from typing import Annotated, Any, Literal

from pydantic import Field, TypeAdapter, model_validator

from firesafety.common.enums import (
    AckResult,
    AuthorityLevel,
    ClockState,
    DecisionEngine,
    DutyState,
    EvacuationMode,
    FaultType,
    FireClass,
    HealthVerdict,
    HvacMode,
    IsolationState,
    ReadyComponent,
    RequestState,
    RiskLevel,
    SimAction,
    SuppressionAgentKind,
    SuppressionAuthority,
    SuppressionState,
    SystemState,
    UtilityState,
)
from firesafety.common.envelope import Envelope, Measurement, StrictModel

Phase3 = Annotated[list[float], Field(min_length=3, max_length=3)]
Fraction = Annotated[float, Field(ge=0.0, le=1.0)]

# Simulation and operator control (§3.1)


class FaultSpec(StrictModel):
    """Sensor fault (docs/CONFIG_REFERENCE.md §5.2). Used in scenario files and in `sim/control`."""

    t: float = 0.0
    until: float | None = None
    node: str
    type: FaultType
    # Gas or zone gas quantity (e.g. "co") for drift, spikes and stuck; None on temperature nodes.
    quantity: str | None = None
    rate_per_min: float | None = None
    low: float | None = None
    high: float | None = None
    probability: Fraction | None = None
    value: float | None = None
    rssi_dbm: float | None = None
    packet_loss_pct: float | None = None
    battery_pct: float | None = None

    @model_validator(mode="after")
    def _required_params(self) -> "FaultSpec":
        required: dict[FaultType, tuple[str, ...]] = {
            FaultType.DRIFT: ("rate_per_min",),
            FaultType.SPIKES: ("low", "high", "probability"),
            FaultType.STUCK: ("value",),
            FaultType.DEAD: (),
            FaultType.LINK: (),
        }
        missing = [name for name in required[self.type] if getattr(self, name) is None]
        if missing:
            raise ValueError(f"fault type {self.type} needs {', '.join(missing)}")
        if self.type == FaultType.LINK and all(
            v is None for v in (self.rssi_dbm, self.packet_loss_pct, self.battery_pct)
        ):
            raise ValueError("fault type link needs at least one of rssi_dbm, packet_loss_pct, battery_pct")
        if self.quantity is not None and self.type in (FaultType.DEAD, FaultType.LINK):
            raise ValueError(f"fault type {self.type} applies to the whole node and takes no quantity")
        if self.until is not None and self.until < self.t:
            raise ValueError("fault 'until' is before 't'")
        return self


class SimClockMessage(Envelope):
    """`sim/clock`. While idle: `run_id == ""`, `sim_time == 0`, `scenario_id == ""`."""

    scenario_id: str = ""
    state: ClockState
    speed: float = Field(gt=0.0)


class SimControl(Envelope):
    """`sim/control`. `load_run_id` (only with `load`) is the id of the run to create."""

    action: SimAction
    scenario_id: str | None = None
    seed: int | None = None
    speed: float | None = Field(default=None, ge=0.05, le=20.0)
    load_run_id: str | None = None
    fault: FaultSpec | None = None

    @model_validator(mode="after")
    def _action_params(self) -> "SimControl":
        if self.action == SimAction.LOAD and not self.scenario_id:
            raise ValueError("action load needs scenario_id")
        if self.action == SimAction.SET_SPEED and self.speed is None:
            raise ValueError("action set_speed needs speed")
        if self.action == SimAction.INJECT_FAULT and self.fault is None:
            raise ValueError("action inject_fault needs fault")
        return self


class SimTruth(Envelope):
    """`sim/truth`: ground-truth marker for the recorder (e.g. event `scenario_event`, `fault`, `effect`)."""

    event: str
    target: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)


class SimReady(Envelope):
    """`sim/ready`: the envelope `run_id` is the run the component is ready for (or `""`)."""

    component: ReadyComponent


class OperatorVeto(Envelope):
    """`operator/veto`. Without `request_id` the current pending A4 request is vetoed."""

    request_id: str | None = None


class OperatorReset(Envelope):
    """`operator/reset`: `target` is a block id (zone reset) or a node id (sensor back in service)."""

    target: str


# Perception (§3.2)


class RawTemperature(Envelope):
    kind: Literal["temperature"] = "temperature"
    value: float


class RawGas(Envelope):
    kind: Literal["gas"] = "gas"
    co: float
    co2: float
    o3: float
    h2: float
    smoke: float


class RawEnergy(Envelope):
    kind: Literal["energy"] = "energy"
    i: Phase3
    u: Phase3
    i_leak: float
    arc: bool
    duty_state: DutyState


class RawZoneGas(Envelope):
    kind: Literal["zone_gas"] = "zone_gas"
    co: float
    h2: float
    smoke: float


class RawAirflow(Envelope):
    kind: Literal["airflow"] = "airflow"
    v_air: float
    direction: float
    hvac_mode: HvacMode


RawSample = Annotated[
    RawTemperature | RawGas | RawEnergy | RawZoneGas | RawAirflow,
    Field(discriminator="kind"),
]
RAW_SAMPLE_ADAPTER: TypeAdapter[RawSample] = TypeAdapter(RawSample)


class RawWorkers(Envelope):
    occupancy: int = Field(ge=0)
    at_assembly: int = Field(ge=0)
    man_down_ids: list[str] = Field(default_factory=list)


class Heartbeat(Envelope):
    alive: bool
    uptime_s: float
    battery_pct: float | None = None


class LinkQuality(Envelope):
    rssi_dbm: float
    packet_loss_pct: float


class TemperatureSensorReading(StrictModel):
    value: float | None
    dT_dt: float | None = None
    out_of_range_30s: int = 0


class TemperatureReading(Measurement):
    sensors: dict[str, TemperatureSensorReading]


class EnergyReading(Measurement):
    i_rms: Phase3 | None
    u_rms: Phase3 | None
    phase_asymmetry: float | None
    i_leak: float | None
    arc_flag: bool
    duty_state: DutyState | None
    out_of_range_30s: int = 0


class GasSensorReading(StrictModel):
    co: float | None
    co2: float | None
    o3: float | None
    h2: float | None
    smoke: float | None
    out_of_range_30s: int = 0


class GasReading(Measurement):
    sensors: dict[str, GasSensorReading]


class ZoneGasSensorReading(StrictModel):
    co: float | None
    h2: float | None
    smoke: float | None
    out_of_range_30s: int = 0


class ZoneGasReading(Measurement):
    sensors: dict[str, ZoneGasSensorReading]


class AirflowSensorReading(StrictModel):
    v_air: float | None
    direction: float | None
    out_of_range_30s: int = 0


class AirflowReading(Measurement):
    sensors: dict[str, AirflowSensorReading]
    hvac_mode: HvacMode | None


class WorkersStatus(Measurement):
    occupancy: int = Field(ge=0)
    at_assembly: int = Field(ge=0)
    man_down_ids: list[str] = Field(default_factory=list)


# Horizontal layer (§3.3)


class Verdict(Envelope):
    verdict: HealthVerdict
    reason: str
    quality: Fraction
    substitute_value: float | None = None
    substitute_sources: list[str] = Field(default_factory=list)


# Local and global layers (§3.4, §5)


class MachineFeatures(StrictModel):
    t_max: float | None = None
    t_max_confirmed: float | None = None
    dT_dt_max: float | None = None
    dT_dt_confirmed: float | None = None
    co: float | None = None
    o3: float | None = None
    h2: float | None = None
    smoke: float | None = None
    i_leak: float | None = None
    phase_asymmetry: float | None = None
    arc_flag: bool = False
    duty_state: DutyState | None = None


class MachineStatus(Measurement):
    risk_level: RiskLevel
    fire_class_hint: FireClass | None = None
    reason: str
    risk_score: int = Field(ge=0, le=100)
    level_since: float
    notice_groups: list[str] = Field(default_factory=list)
    warning_groups: list[str] = Field(default_factory=list)
    critical_reasons: list[str] = Field(default_factory=list)
    machine_sources: list[str] = Field(default_factory=list)
    features: MachineFeatures
    isolation_state: IsolationState = IsolationState.ENERGIZED
    derate_percent: int = Field(default=100, ge=0, le=100)
    suppression_state: SuppressionState = SuppressionState.READY
    discharges_left: int = Field(ge=0)
    degraded_inputs: list[str] = Field(default_factory=list)


class FireOrigin(StrictModel):
    machine_id: str
    confidence: Fraction


class ZoneAction(StrictModel):
    """One command of the current incident. `result is None` means the ack is still pending."""

    cmd: str
    target: str
    result: AckResult | None = None
    sim_time: float


class ZoneStatus(Measurement):
    system_state: SystemState
    state_since: float
    zone_risk: RiskLevel
    incident_id: str | None = None
    fire_detected: bool = False
    fire_origin: FireOrigin | None = None
    confirmation: dict[str, list[str]] = Field(default_factory=dict)
    occupancy: int = Field(default=0, ge=0)
    man_down_ids: list[str] = Field(default_factory=list)
    hvac_mode: HvacMode = HvacMode.NORMAL
    actions: list[ZoneAction] = Field(default_factory=list)
    reason: str = ""


class FactoryStatus(Envelope):
    system_state: SystemState
    blocks: dict[str, SystemState]
    active_incidents: list[str] = Field(default_factory=list)


class FactoryEmergency(Envelope):
    incident_id: str | None = None
    evacuation_mode: EvacuationMode = EvacuationMode.NONE
    evacuate_blocks: list[str] = Field(default_factory=list)
    utilities: dict[str, UtilityState] = Field(default_factory=dict)
    suppression_authority: dict[str, SuppressionAuthority] = Field(default_factory=dict)
    psp_called: bool = False


class OperatorRequest(Envelope):
    request_id: str
    action: Literal["full_evacuation"] = "full_evacuation"
    reason: str
    deadline_sim_time: float
    state: RequestState


class BriefOrigin(StrictModel):
    block: str
    machine: str | None = None
    fire_class: FireClass | None = None


class SuppressionSummaryItem(StrictModel):
    machine: str
    agent: SuppressionAgentKind
    discharges_used: int = Field(ge=0)
    discharges_left: int = Field(ge=0)


class Brief(Envelope):
    origin_and_spread: str
    origin: BriefOrigin
    affected_blocks: list[str] = Field(default_factory=list)
    missing_persons_count: int = Field(default=0, ge=0)
    man_down_ids: list[str] = Field(default_factory=list)
    energized_circuits: list[str] = Field(default_factory=list)
    hazmat_inventory: list[str] = Field(default_factory=list)
    suppression_summary: list[SuppressionSummaryItem] = Field(default_factory=list)


# Commands, acknowledgements, actuation (§3.5)


class Command(Envelope):
    """Payload of every `cmd/...` and `act/...` topic.
    `params` examples: `{"percent": 70}`, `{"mode": "containment"}`, `{"agent": "N2"}`.
    """

    authority_level: AuthorityLevel
    params: dict[str, Any] = Field(default_factory=dict)
    reason: str
    incident_id: str | None = None


class Ack(Envelope):
    cmd_msg_id: str
    result: AckResult
    detail: str = ""


# Crisis reports and observability (§3.6, §5.4)


class SuppressionReport(Envelope):
    target: str
    ordered_by: str
    agent: SuppressionAgentKind
    suppression_state: SuppressionState
    discharges_left: int = Field(ge=0)


class EvacuationReport(Envelope):
    evacuation_mode: EvacuationMode
    blocks: list[str] = Field(default_factory=list)
    avoid_blocks: list[str] = Field(default_factory=list)
    persons_to_evacuate: int = Field(default=0, ge=0)
    persons_safe: int = Field(default=0, ge=0)
    man_down_ids: list[str] = Field(default_factory=list)


class LlmTraceInfo(StrictModel):
    model: str
    prompt_hash: str
    input_tokens: int = 0
    output_tokens: int = 0
    tool_rounds: int = 0
    retries: int = 0


class DecisionTrace(Envelope):
    engine: DecisionEngine
    trigger: str
    sim_time_triggered: float
    sim_time_applied: float
    wall_ms: float
    context: dict[str, Any]
    proposal: dict[str, Any] | None = None
    guard_rejections: list[str] = Field(default_factory=list)
    error: str | None = None
    llm: LlmTraceInfo | None = None
