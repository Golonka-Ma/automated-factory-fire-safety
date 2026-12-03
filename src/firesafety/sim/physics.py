"""Physical state of machines and zones (PLAN §6.2, docs/CONFIG_REFERENCE.md §5.1).

Value of a parameter at time `t`, in order of precedence:
1. the latest override (scripted event, scenario effect or built-in actuator effect; latest wins),
2. the scenario trajectory,
3. the base value (class default from `simulator.yaml` + `initial` overrides of the scenario).

Targets: `<block>.<machine>` and `<block>.zone`. Workers are handled by `workers.py`.
"""

import math
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np

from firesafety.common.config import SimulatorConfig, Topology
from firesafety.common.enums import DutyState, HvacMode, SuppressionAgentKind
from firesafety.sim.scenario import ZONE_SUFFIX, EffectItem, Scenario, Trajectory

PHASE_WEIGHTS = (0.5, -0.5, 0.0)
EffectHook = Literal["on_derate", "on_isolate", "on_suppress", "on_containment", "on_cutoff"]
OverrideSource = Literal["event", "effect", "builtin"]


@dataclass
class Override:
    applied_at: float
    source: OverrideSource
    value: Any = None
    to: float | None = None
    tau_s: float | None = None
    start_value: float | None = None

    def value_at(self, t: float) -> Any:
        if self.tau_s is None:
            return self.value
        assert self.to is not None and self.start_value is not None
        return self.to + (self.start_value - self.to) * math.exp(-(t - self.applied_at) / self.tau_s)


@dataclass
class MachineElectrical:
    i_base: list[float]
    u_base: list[float]
    agent: SuppressionAgentKind
    discharges_left: int
    derate_percent: int = 100
    isolated: bool = False


@dataclass
class _Track:
    times: list[float]
    values: list[Any]
    interp: Literal["linear", "step"]
    scale: float = 1.0


@dataclass
class PhysicalModel:
    scenario: Scenario
    topology: Topology
    sim: SimulatorConfig
    rng: np.random.Generator
    base: dict[str, dict[str, Any]] = field(default_factory=dict, init=False)
    electrical: dict[str, MachineElectrical] = field(default_factory=dict, init=False)
    _tracks: dict[tuple[str, str], _Track] = field(default_factory=dict, init=False)
    _overrides: dict[tuple[str, str], Override] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        for ref in self.topology.machines():
            defaults = self.sim.machine_defaults[ref.machine_class]
            params = defaults.model_dump(exclude={"i_base", "u_base"})
            params["arc"] = False
            params.update(self.scenario.initial.machines.get(ref.ref, {}))
            self.base[ref.ref] = params
            self.electrical[ref.ref] = MachineElectrical(
                i_base=list(defaults.i_base),
                u_base=list(defaults.u_base),
                agent=ref.suppression,
                discharges_left=self.topology.suppression_units[ref.suppression].discharges,
            )
        for block in self.topology.blocks:
            target = zone_target(block)
            params = self.sim.zone_defaults.model_dump()
            params.update(self.scenario.initial.zones.get(target, {}))
            self.base[target] = params
        for traj in self.scenario.trajectories:
            self._tracks[(traj.target, traj.param)] = self._make_track(traj)

    def _make_track(self, traj: Trajectory) -> _Track:
        scale = 1.0
        jitter = self.scenario.amplitude_jitter_pct
        if jitter > 0 and traj.interp == "linear":
            scale = 1.0 + float(self.rng.uniform(-jitter, jitter)) / 100.0
        return _Track([t for t, _ in traj.keyframes], [v for _, v in traj.keyframes], traj.interp, scale)

    #  values --

    def value(self, target: str, param: str, t: float) -> Any:
        override = self._overrides.get((target, param))
        if override is not None:
            return override.value_at(t)
        track = self._tracks.get((target, param))
        if track is not None and t >= track.times[0]:
            return _interpolate(track, t)
        return self.base[target][param]

    def numeric(self, target: str, param: str, t: float) -> float:
        return float(self.value(target, param, t))

    # overrides

    def set_param(self, target: str, param: str, value: Any, t: float, source: OverrideSource) -> None:
        self._overrides[(target, param)] = Override(applied_at=t, source=source, value=value)

    def relax_param(
        self, target: str, param: str, to: float, tau_s: float, t: float, source: OverrideSource
    ) -> None:
        start = self.numeric(target, param, t)
        self._overrides[(target, param)] = Override(t, source, to=to, tau_s=tau_s, start_value=start)

    def clear_builtin(self, target: str, params: tuple[str, ...]) -> None:
        for param in params:
            override = self._overrides.get((target, param))
            if override is not None and override.source == "builtin":
                del self._overrides[(target, param)]

    def apply_effects(self, target: str, hook: EffectHook, t: float) -> list[EffectItem]:
        """Apply the scenario effects of `target` for `hook`; returns the applied items."""
        effects = self.scenario.effects.get(target)
        items: list[EffectItem] = list(getattr(effects, hook)) if effects is not None else []
        for item in items:
            item_target = item.target or target
            if item.set is not None:
                for param, value in item.set.items():
                    self.set_param(item_target, param, value, t, "effect")
            else:
                assert item.param is not None and item.to is not None and item.tau_s is not None
                self.relax_param(item_target, item.param, item.to, item.tau_s, t, "effect")
        return items

    # electrical model

    def currents(self, target: str, t: float) -> list[float]:
        el = self.electrical[target]
        if el.isolated:
            return [0.0, 0.0, 0.0]
        load = self.numeric(target, "load", t)
        imbalance = self.numeric(target, "phase_imbalance_pct", t)
        factor = load * el.derate_percent / 100.0
        weights = zip(el.i_base, PHASE_WEIGHTS, strict=True)
        return [i * factor * (1.0 + imbalance / 100.0 * w) for i, w in weights]

    def voltages(self, target: str) -> list[float]:
        return list(self.electrical[target].u_base)

    # actuators (used by the mock PLC)

    def derate(self, target: str, percent: int, t: float) -> None:
        self.electrical[target].derate_percent = percent
        self.apply_effects(target, "on_derate", t)

    def isolate(self, target: str, t: float) -> None:
        el = self.electrical[target]
        if el.isolated:
            return
        el.isolated = True
        self.set_param(target, "i_leak", 0.0, t, "builtin")
        self.set_param(target, "arc", False, t, "builtin")
        self.set_param(target, "duty_state", DutyState.OFF.value, t, "builtin")
        self.apply_effects(target, "on_isolate", t)

    def reset(self, target: str) -> None:
        el = self.electrical[target]
        el.isolated = False
        el.derate_percent = 100
        self.clear_builtin(target, ("i_leak", "arc", "duty_state"))

    def discharge(self, target: str, t: float) -> bool:
        """Release one discharge; False if the unit is empty."""
        el = self.electrical[target]
        if el.discharges_left <= 0:
            return False
        el.discharges_left -= 1
        self.apply_effects(target, "on_suppress", t)
        return True

    def set_hvac(self, block: str, mode: HvacMode, t: float) -> None:
        target = zone_target(block)
        if mode == HvacMode.CONTAINMENT:
            self.set_param(target, "hvac_mode", HvacMode.CONTAINMENT.value, t, "builtin")
            hvac = self.sim.hvac_containment
            self.relax_param(target, "v_air", hvac.v_air, hvac.tau_s, t, "builtin")
            self.apply_effects(target, "on_containment", t)
        else:
            self.clear_builtin(target, ("hvac_mode", "v_air"))

    def cutoff(self, block: str, t: float) -> None:
        for machine in self.topology.blocks[block].machines:
            target = f"{block}.{machine}"
            self.isolate(target, t)
            self.apply_effects(target, "on_cutoff", t)
        self.apply_effects(zone_target(block), "on_cutoff", t)


def zone_target(block: str) -> str:
    return f"{block}.{ZONE_SUFFIX}"


def _interpolate(track: _Track, t: float) -> Any:
    times, values = track.times, track.values
    if t >= times[-1]:
        last = values[-1]
        return last * track.scale if track.interp == "linear" else last
    # index of the last keyframe with time <= t
    idx = max(i for i, kt in enumerate(times) if kt <= t)
    if track.interp == "step":
        return values[idx]
    t0, t1 = times[idx], times[idx + 1]
    v0, v1 = values[idx], values[idx + 1]
    value = v0 if t1 == t0 else v0 + (v1 - v0) * (t - t0) / (t1 - t0)
    return value * track.scale
