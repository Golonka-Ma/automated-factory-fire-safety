"""Configuration models and loading (docs/CONFIG_REFERENCE.md §1–§4).

All models reject unknown keys. `load_config()` reads `factory_topology.yaml`, `rules.yaml` and
`simulator.yaml` from `CONFIG_DIR`; `Settings.from_env()` reads the environment variables.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from string import Template
from typing import Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from firesafety.common.enums import (
    DecisionEngine,
    DutyState,
    HvacMode,
    MachineClass,
    NodeKind,
    SuppressionAgentKind,
)


class ConfigModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# factory_topology.yaml


class TopologyMachine(ConfigModel):
    machine_class: MachineClass = Field(alias="class")
    suppression: SuppressionAgentKind


class ZoneSensors(ConfigModel):
    zone_gas: list[str]
    airflow: list[str]


class Block(ConfigModel):
    name: str
    occupancy: int = Field(ge=0)
    hazmat: list[str] = Field(default_factory=list)
    neighbors: list[str] = Field(default_factory=list)
    zone_sensors: ZoneSensors
    machines: dict[str, TopologyMachine]


class MachineSensors(ConfigModel):
    temperature: list[str]
    gas: list[str]
    energy: list[str]


class SuppressionUnit(ConfigModel):
    discharges: int = Field(ge=0)


@dataclass(frozen=True)
class MachineRef:
    block: str
    machine: str
    machine_class: MachineClass
    suppression: SuppressionAgentKind

    @property
    def ref(self) -> str:
        """`<block>.<machine>`, e.g. `B1.SZ-07`."""
        return f"{self.block}.{self.machine}"


@dataclass(frozen=True)
class NodeRef:
    node_id: str
    block: str
    owner: str  # machine id or "zone"
    sensor: str  # e.g. "T1", "ZG2"
    kind: NodeKind


ZONE_OWNER = "zone"


class Topology(ConfigModel):
    blocks: dict[str, Block]
    machine_sensors: MachineSensors
    suppression_units: dict[SuppressionAgentKind, SuppressionUnit]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        machine_ids: set[str] = set()
        for block_id, block in self.blocks.items():
            for neighbor in block.neighbors:
                if neighbor not in self.blocks:
                    raise ValueError(f"block {block_id}: unknown neighbor {neighbor}")
            for machine_id, machine in block.machines.items():
                if machine.suppression not in self.suppression_units:
                    raise ValueError(f"machine {machine_id}: no suppression unit {machine.suppression}")
                if machine_id in machine_ids or machine_id == ZONE_OWNER:
                    raise ValueError(f"machine id {machine_id} is not unique")
                machine_ids.add(machine_id)
        return self

    def machines(self) -> list[MachineRef]:
        return [
            MachineRef(block_id, machine_id, machine.machine_class, machine.suppression)
            for block_id, block in self.blocks.items()
            for machine_id, machine in block.machines.items()
        ]

    def machine(self, block: str, machine: str) -> MachineRef:
        spec = self.blocks[block].machines[machine]
        return MachineRef(block, machine, spec.machine_class, spec.suppression)

    def nodes_of_machine(self, block: str, machine: str) -> list[NodeRef]:
        if machine not in self.blocks[block].machines:
            raise KeyError(f"unknown machine {block}.{machine}")
        sensors = self.machine_sensors
        groups = (
            (NodeKind.TEMPERATURE, sensors.temperature),
            (NodeKind.GAS, sensors.gas),
            (NodeKind.ENERGY, sensors.energy),
        )
        return [
            NodeRef(f"{block}.{machine}.{sensor}", block, machine, sensor, kind)
            for kind, names in groups
            for sensor in names
        ]

    def zone_nodes(self, block: str) -> list[NodeRef]:
        zs = self.blocks[block].zone_sensors
        groups = ((NodeKind.ZONE_GAS, zs.zone_gas), (NodeKind.AIRFLOW, zs.airflow))
        return [
            NodeRef(f"{block}.{ZONE_OWNER}.{sensor}", block, ZONE_OWNER, sensor, kind)
            for kind, names in groups
            for sensor in names
        ]

    def nodes(self) -> list[NodeRef]:
        """All sensor nodes, sorted by node id (the simulator's processing order)."""
        result: list[NodeRef] = []
        for block_id, block in self.blocks.items():
            for machine_id in block.machines:
                result.extend(self.nodes_of_machine(block_id, machine_id))
            result.extend(self.zone_nodes(block_id))
        return sorted(result, key=lambda n: n.node_id)

    def node(self, node_id: str) -> NodeRef:
        for node in self.nodes():
            if node.node_id == node_id:
                return node
        raise KeyError(f"unknown node {node_id}")

    def neighbor_groups(self) -> list[list[str]]:
        """Temperature sensors of each machine (diagnostic neighbor groups, PLAN §3.2)."""
        groups: list[list[str]] = []
        for ref in self.machines():
            nodes = self.nodes_of_machine(ref.block, ref.machine)
            groups.append([n.node_id for n in nodes if n.kind == NodeKind.TEMPERATURE])
        return groups


# rules.yaml


class Thresholds(ConfigModel):
    notice: float
    warning: float | None = None


class MachineClassRules(ConfigModel):
    t_max: Thresholds


class MachineIndicators(ConfigModel):
    dT_dt: Thresholds
    o3: Thresholds
    co: Thresholds
    h2: Thresholds
    smoke: Thresholds
    i_leak: Thresholds
    phase_asymmetry: Thresholds


class CriticalRules(ConfigModel):
    t_max_confirmed: float
    h2: float
    warning_no_improvement_s: float
    improvement_ratio: float


class OverloadRules(ConfigModel):
    t_max_offset: float
    dT_dt_factor: float


class ZoneIndicators(ConfigModel):
    co: Thresholds
    h2: Thresholds
    smoke: Thresholds


class CalmRules(ConfigModel):
    ratio: float
    verdict_quiet_s: float


class SourceRules(ConfigModel):
    arc_recent_s: float


class RiskScoreRules(ConfigModel):
    scale: float
    max_below_critical: int
    min_critical: int


class ZoneRules(ConfigModel):
    return_to_observation_s: float
    escalate_unresolved_critical_s: float
    derate_percent: int = Field(ge=0, le=100)


class FactoryRules(ConfigModel):
    a4_countdown_s: float
    man_down_escalation_s: float
    ineffective_suppression_s: float
    emergency_period_s: float


class SuppressionRules(ConfigModel):
    ack_timeout_s: float


class FireSupportRules(ConfigModel):
    brief_period_s: float


class GuardRules(ConfigModel):
    suppress_requires_confirmation: bool


class DiagnosticRules(ConfigModel):
    heartbeat_period_s: float
    dead_after_missed: int
    sigma: dict[str, float]
    degraded_deviation_sigma: float
    degraded_hold_s: float
    quarantine_deviation_sigma: float
    quarantine_hold_s: float
    out_of_range_quarantine_count: int
    rssi_min_dbm: float
    packet_loss_max_pct: float
    battery_min_pct: float
    recovery_hold_s: float
    dead_recovery_s: float
    verdict_republish_s: float


class ReaderRules(ConfigModel):
    median_window_s: float
    slope_window_s: float
    slope_min_span_s: float
    stale_after_s: float
    arc_latch_s: float
    buffer_s: float
    out_of_range_window_s: float


class Rules(ConfigModel):
    machine_classes: dict[MachineClass, MachineClassRules]
    machine_indicators: MachineIndicators
    critical: CriticalRules
    overload: OverloadRules
    zone_indicators: ZoneIndicators
    calm: CalmRules
    hysteresis_s: float
    trace_period_s: float
    sources: SourceRules
    risk_score: RiskScoreRules
    fire_origin_confidence_sources: int = Field(ge=1)
    memory_s: float
    zone: ZoneRules
    factory: FactoryRules
    suppression: SuppressionRules
    fire_support: FireSupportRules
    guards: GuardRules
    diagnostics: DiagnosticRules
    readers: ReaderRules
    plausible_range: dict[str, tuple[float, float]]

    @model_validator(mode="after")
    def _all_classes(self) -> Self:
        missing = set(MachineClass) - set(self.machine_classes)
        if missing:
            raise ValueError(f"machine_classes is missing: {sorted(missing)}")
        return self


# simulator.yaml


class LinkDefault(ConfigModel):
    rssi_dbm: float
    packet_loss_pct: float
    battery_pct: float


class WorkersSim(ConfigModel):
    evacuation_period_s: float
    evacuation_per_period: int = Field(ge=0)


class HvacContainment(ConfigModel):
    v_air: float
    tau_s: float


class MachineDefaults(ConfigModel):
    t_body: float
    load: float
    i_base: list[float] = Field(min_length=3, max_length=3)
    u_base: list[float] = Field(min_length=3, max_length=3)
    phase_imbalance_pct: float
    i_leak: float
    duty_state: DutyState
    co: float
    co2: float
    o3: float
    h2: float
    smoke: float


class ZoneDefaults(ConfigModel):
    co: float
    h2: float
    smoke: float
    v_air: float
    direction: float
    hvac_mode: HvacMode


class SimulatorConfig(ConfigModel):
    dt_s: float = Field(gt=0)
    raw_rate_hz: float = Field(gt=0)
    clock_period_s: float = Field(gt=0)
    heartbeat_period_s: float = Field(gt=0)
    plc_delay_s: float = Field(ge=0)
    noise_std: dict[str, float]
    sensor_offsets: dict[str, float]
    link_default: LinkDefault
    workers: WorkersSim
    hvac_containment: HvacContainment
    machine_defaults: dict[MachineClass, MachineDefaults]
    zone_defaults: ZoneDefaults

    @model_validator(mode="after")
    def _all_classes(self) -> Self:
        missing = set(MachineClass) - set(self.machine_defaults)
        if missing:
            raise ValueError(f"machine_defaults is missing: {sorted(missing)}")
        return self


# Loading


class AppConfig(ConfigModel):
    topology: Topology
    rules: Rules
    simulator: SimulatorConfig


TOPOLOGY_FILE = "factory_topology.yaml"
RULES_FILE = "rules.yaml"
SIMULATOR_FILE = "simulator.yaml"


def _read_yaml(path: Path) -> Any:
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def load_config(config_dir: str | Path | None = None) -> AppConfig:
    """Load the three configuration files from `config_dir` (default: `Settings.from_env().config_dir`)."""
    directory = Path(config_dir) if config_dir is not None else Settings.from_env().config_dir
    return AppConfig(
        topology=Topology.model_validate(_read_yaml(directory / TOPOLOGY_FILE)),
        rules=Rules.model_validate(_read_yaml(directory / RULES_FILE)),
        simulator=SimulatorConfig.model_validate(_read_yaml(directory / SIMULATOR_FILE)),
    )


LlmAgentType = Literal["machine", "zone", "factory", "fire_support"]
LLM_AGENT_TYPES: tuple[LlmAgentType, ...] = ("machine", "zone", "factory", "fire_support")


class LlmConfig(ConfigModel):
    # "oracle" is a test-only stand-in for Ollama that answers with the deterministic decision (D36).
    provider: Literal["ollama", "oracle"] = "ollama"
    # Agent types on the LangGraph decider when DECISION_ENGINE=langgraph; the others stay deterministic.
    agents: list[LlmAgentType] = Field(default_factory=lambda: list(LLM_AGENT_TYPES))
    base_url: str = Field(pattern=r"^https?://[^\s/]+(?:/[^\s]*)?$")

    model: str = Field(min_length=1)
    temperature: float = Field(ge=0, allow_inf_nan=False)
    seed: int
    num_ctx: int = Field(gt=0)
    num_predict: int = Field(gt=0)
    keep_alive: str = Field(min_length=1)
    timeout_s: float = Field(gt=0, allow_inf_nan=False)
    max_concurrency: int = Field(gt=0)
    max_attempts: int = Field(gt=0)
    tools: bool
    max_tool_rounds: int = Field(ge=0)
    recursion_limit: int = Field(gt=0)
    target_sim_latency_s: float = Field(gt=0, allow_inf_nan=False)


def load_llm_config(config_dir: str | Path, environ: Mapping[str, str] | None = None) -> LlmConfig:
    """Load LLM settings on demand. Substitute environment values after parsing YAML."""
    env = os.environ if environ is None else environ
    values = _read_yaml(Path(config_dir) / "llm.yaml")
    if not isinstance(values, dict):
        raise ValueError("llm.yaml must contain a mapping")
    variables = dict(env)
    variables["OLLAMA_BASE_URL"] = env.get("OLLAMA_BASE_URL") or "http://localhost:11434"
    for key, value in values.items():
        if isinstance(value, str):
            try:
                values[key] = Template(value).substitute(variables)
            except KeyError as exc:
                raise ValueError(f"llm.yaml: missing environment variable {exc}") from exc
    for key, variable in (("model", "LLM_MODEL"), ("provider", "LLM_PROVIDER")):
        if env.get(variable):
            values[key] = env[variable]
    if env.get("LLM_AGENTS"):
        values["agents"] = [a.strip() for a in env["LLM_AGENTS"].split(",") if a.strip()]
    return LlmConfig.model_validate(values)


# Environment variables (CONFIG_REFERENCE §1)


class Settings(ConfigModel):
    mqtt_host: str = "localhost"
    mqtt_port: int = 1883
    sim_speed: float = Field(default=1.0, ge=0.05, le=20.0)
    decision_engine: DecisionEngine = DecisionEngine.DETERMINISTIC
    ollama_base_url: str = "http://localhost:11434"
    llm_model: str | None = None
    config_dir: Path = Path("config")
    scenarios_dir: Path = Path("scenarios")
    runs_dir: Path = Path("runs")
    results_dir: Path = Path("results")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if environ is None else environ
        names = {
            "mqtt_host": "MQTT_HOST",
            "mqtt_port": "MQTT_PORT",
            "sim_speed": "SIM_SPEED",
            "decision_engine": "DECISION_ENGINE",
            "ollama_base_url": "OLLAMA_BASE_URL",
            "llm_model": "LLM_MODEL",
            "config_dir": "CONFIG_DIR",
            "scenarios_dir": "SCENARIOS_DIR",
            "runs_dir": "RUNS_DIR",
            "results_dir": "RESULTS_DIR",
        }

        # Empty variables (e.g. `LLM_MODEL=` in .env) mean "use the default".
        values = {field: env[var] for field, var in names.items() if env.get(var)}
        return cls.model_validate(values)
