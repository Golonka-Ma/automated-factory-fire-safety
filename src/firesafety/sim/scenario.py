"""Scenario file model, loading and validation (docs/CONFIG_REFERENCE.md §5, PLAN §6.3–6.4)."""

import json
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import Field, model_validator

from firesafety.common.config import Topology
from firesafety.common.enums import FaultType, NodeKind, RiskLevel
from firesafety.common.envelope import StrictModel
from firesafety.common.messages import FaultSpec
from firesafety.sim.faults import GAS_QUANTITIES

MACHINE_PARAMS = frozenset(
    {"t_body", "load", "phase_imbalance_pct", "i_leak", "arc", "duty_state", "co", "co2", "o3", "h2", "smoke"}
)
ZONE_PARAMS = frozenset({"co", "h2", "smoke", "v_air", "direction", "hvac_mode"})
WORKER_PARAMS = frozenset({"man_down"})
NON_NUMERIC_PARAMS = frozenset({"arc", "duty_state", "hvac_mode", "man_down"})


ZONE_SUFFIX = "zone"
WORKERS_SUFFIX = "workers"
VALUE_FAULTS = frozenset({FaultType.DRIFT, FaultType.SPIKES, FaultType.STUCK})


class Trajectory(StrictModel):
    target: str
    param: str
    keyframes: list[tuple[float, Any]] = Field(min_length=1)
    interp: Literal["linear", "step"] = "linear"

    @model_validator(mode="after")
    def _check(self) -> Self:
        times = [t for t, _ in self.keyframes]
        if times != sorted(times):
            raise ValueError(f"trajectory {self.target}.{self.param}: keyframe times must be ascending")
        if self.interp == "linear":
            if self.param in NON_NUMERIC_PARAMS:
                raise ValueError(f"trajectory {self.target}.{self.param}: use interp 'step' for this param")
            for _, value in self.keyframes:
                if isinstance(value, bool) or not isinstance(value, int | float):
                    raise ValueError(f"trajectory {self.target}.{self.param}: linear keyframes need numbers")
        return self


class Event(StrictModel):
    t: float
    target: str
    set: dict[str, Any] = Field(min_length=1)


class EffectItem(StrictModel):
    """`{param, to, tau_s, target?}` (exponential relaxation) or `{set, target?}` (immediate)."""

    param: str | None = None
    to: float | None = None
    tau_s: float | None = Field(default=None, gt=0)
    set: dict[str, Any] | None = None
    target: str | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        relax = self.param is not None and self.to is not None and self.tau_s is not None
        if relax == (self.set is not None):
            raise ValueError("effect item needs either {param, to, tau_s} or {set}")
        return self


class TargetEffects(StrictModel):
    on_derate: list[EffectItem] = Field(default_factory=list)
    on_isolate: list[EffectItem] = Field(default_factory=list)
    on_suppress: list[EffectItem] = Field(default_factory=list)
    on_containment: list[EffectItem] = Field(default_factory=list)
    on_cutoff: list[EffectItem] = Field(default_factory=list)


class OperatorAction(StrictModel):
    """At a fixed time `t`, or `after_request_s` after each new A4 request (a reaction to the request)."""

    t: float | None = None
    after_request_s: float | None = Field(default=None, ge=0)
    action: Literal["veto", "reset"]
    target: str | None = None

    @model_validator(mode="after")
    def _one_trigger(self) -> Self:
        if (self.t is None) == (self.after_request_s is None):
            raise ValueError("operator action needs exactly one of 't' and 'after_request_s'")
        return self


ExpectedType = Literal[
    "zone_state", "machine_level", "command", "verdict", "evacuation_mode", "a4_request", "brief"
]


class ExpectedItem(StrictModel):
    type: ExpectedType
    block: str | None = None
    value: str | None = None
    target: str | None = None
    at_least: RiskLevel | None = None
    action: str | None = None
    node: str | None = None
    within: tuple[float, float] | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        required = {
            "zone_state": ("value",),
            "machine_level": ("target", "at_least"),
            "verdict": ("node", "value"),
            "evacuation_mode": ("value",),
        }.get(self.type, ())
        missing = [name for name in required if getattr(self, name) is None]
        if missing:
            raise ValueError(f"expected item {self.type} needs {', '.join(missing)}")
        if self.within is not None and self.within[0] > self.within[1]:
            raise ValueError("expected item 'within' must be [t_from, t_to] with t_from <= t_to")
        return self

    def describe(self) -> str:
        fields = [
            f"{name}={getattr(self, name)}"
            for name in ("block", "target", "node", "action", "value", "at_least")
            if getattr(self, name) is not None
        ]
        window = f" within [{self.within[0]:g}, {self.within[1]:g}]" if self.within else ""
        return f"{self.type} {' '.join(fields)}{window}".replace("  ", " ").strip()


class Expected(StrictModel):
    must: list[ExpectedItem] = Field(default_factory=list)
    must_not: list[ExpectedItem] = Field(default_factory=list)

    @model_validator(mode="after")
    def _must_have_windows(self) -> Self:
        for item in self.must:
            if item.within is None:
                raise ValueError(f"must item {item.type} needs 'within'")
        return self


class Initial(StrictModel):
    machines: dict[str, dict[str, Any]] = Field(default_factory=dict)
    zones: dict[str, dict[str, Any]] = Field(default_factory=dict)
    occupancy: dict[str, int] = Field(default_factory=dict)


class Scenario(StrictModel):
    scenario_id: str
    name: str
    description: str = ""
    # `baseline`: the deterministic engine passes every item; `challenge`: the ground truth follows the
    # scenario physics only and the deterministic engine may fail (PLAN §6.3).
    suite: Literal["baseline", "challenge"] = "baseline"
    duration_s: float = Field(gt=0)
    initial: Initial = Field(default_factory=Initial)
    trajectories: list[Trajectory] = Field(default_factory=list)
    events: list[Event] = Field(default_factory=list)
    faults: list[FaultSpec] = Field(default_factory=list)
    operator: list[OperatorAction] = Field(default_factory=list)
    effects: dict[str, TargetEffects] = Field(default_factory=dict)
    expected: Expected = Field(default_factory=Expected)
    amplitude_jitter_pct: float = Field(default=0.0, ge=0.0)


# target helpers


def target_kind(target: str, topology: Topology) -> Literal["machine", "zone", "workers"]:
    """Kind of a scenario target: `<block>.<machine>`, `<block>.zone` or `<block>.workers`."""
    block, sep, rest = target.partition(".")
    if not sep or block not in topology.blocks:
        raise ValueError(f"unknown target {target!r}")
    if rest == ZONE_SUFFIX:
        return "zone"
    if rest == WORKERS_SUFFIX:
        return "workers"
    if rest in topology.blocks[block].machines:
        return "machine"
    raise ValueError(f"unknown target {target!r}")


_PARAMS = {"machine": MACHINE_PARAMS, "zone": ZONE_PARAMS, "workers": WORKER_PARAMS}


def validate_scenario(scenario: Scenario, topology: Topology) -> None:
    """Check targets, params, fault nodes and time windows against the topology; raises `ValueError`."""
    problems: list[str] = []

    def check_param(target: str, param: str, where: str) -> None:
        try:
            kind = target_kind(target, topology)
        except ValueError as exc:
            problems.append(f"{where}: {exc}")
            return
        if param not in _PARAMS[kind]:
            problems.append(f"{where}: param {param!r} is not valid for a {kind} target")

    for target, params in scenario.initial.machines.items():
        for param in params:
            check_param(target, param, "initial.machines")
    for target, params in scenario.initial.zones.items():
        for param in params:
            check_param(target, param, "initial.zones")
    for block in scenario.initial.occupancy:
        if block not in topology.blocks:
            problems.append(f"initial.occupancy: unknown block {block!r}")
    for traj in scenario.trajectories:
        check_param(traj.target, traj.param, "trajectories")
    for event in scenario.events:
        for param in event.set:
            check_param(event.target, param, f"event at t={event.t:g}")
    for target, effects in scenario.effects.items():
        try:
            target_kind(target, topology)
        except ValueError as exc:
            problems.append(f"effects: {exc}")
        for hook in ("on_derate", "on_isolate", "on_suppress", "on_containment", "on_cutoff"):
            for item in getattr(effects, hook):
                item_target = item.target or target
                params = [item.param] if item.param is not None else list(item.set or {})
                for param in params:
                    check_param(item_target, param, f"effects.{target}.{hook}")
    node_kinds = {node.node_id: node.kind for node in topology.nodes()}
    for fault in scenario.faults:
        kind = node_kinds.get(fault.node)
        if kind is None:
            problems.append(f"fault: unknown node {fault.node!r}")
        elif fault.type in VALUE_FAULTS:
            quantities = GAS_QUANTITIES.get(kind)
            if kind == NodeKind.TEMPERATURE and fault.quantity is not None:
                problems.append(f"fault: temperature node {fault.node} takes no quantity")
            elif quantities is not None and fault.quantity not in quantities:
                names = ", ".join(quantities)
                problems.append(f"fault: {fault.type} on {fault.node} needs a quantity out of {names}")
            elif kind != NodeKind.TEMPERATURE and quantities is None:
                problems.append(f"fault: {fault.type} is not supported on {kind} nodes ({fault.node})")
    for section, items in (("must", scenario.expected.must), ("must_not", scenario.expected.must_not)):
        for item in items:
            if item.within is not None and item.within[0] > scenario.duration_s:
                problems.append(f"expected.{section}: window {item.within} starts after the end of the run")
    if problems:
        raise ValueError(f"scenario {scenario.scenario_id}: " + "; ".join(problems))


# loading


def load_scenario(path: str | Path) -> Scenario:
    with Path(path).open(encoding="utf-8") as fh:
        return Scenario.model_validate(json.load(fh))


def find_scenarios(directory: str | Path) -> dict[str, Path]:
    """Index every `*.json` file of `directory` by its `scenario_id`."""
    index: dict[str, Path] = {}
    for path in sorted(Path(directory).glob("*.json")):
        with path.open(encoding="utf-8") as fh:
            scenario_id = json.load(fh).get("scenario_id")
        if not scenario_id:
            continue
        if scenario_id in index:
            raise ValueError(f"scenario id {scenario_id!r} is used by {index[scenario_id]} and {path}")
        index[scenario_id] = path
    return index


def load_scenario_by_id(scenario_id: str, directory: str | Path) -> Scenario:
    index = find_scenarios(directory)
    if scenario_id not in index:
        raise KeyError(f"no scenario with id {scenario_id!r} in {directory} (known: {sorted(index)})")
    return load_scenario(index[scenario_id])
