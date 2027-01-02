import math
from pathlib import Path

import numpy as np
import pytest

from firesafety.common.config import load_config
from firesafety.common.enums import HvacMode, MachineClass
from firesafety.sim.physics import PhysicalModel
from firesafety.sim.scenario import Scenario, load_scenario_by_id

ROOT = Path(__file__).resolve().parents[2]
CONFIG = load_config(ROOT / "config")
SZ07 = "B1.SZ-07"
S5 = load_scenario_by_id("S5", ROOT / "scenarios")


def test_s5_indicators_stay_between_notice_and_warning_until_the_breakdown() -> None:
    """The S5 trap (without jitter): every group at NOTICE by 300 s, none at WARNING before the arc."""
    scenario = S5.model_copy(update={"amplitude_jitter_pct": 0.0})
    model = PhysicalModel(scenario, CONFIG.topology, CONFIG.simulator, np.random.default_rng(1))
    ind = CONFIG.rules.machine_indicators
    cabinet = CONFIG.rules.machine_classes[MachineClass.CABINET]
    limits = {"o3": ind.o3, "co": ind.co, "smoke": ind.smoke, "i_leak": ind.i_leak, "t_body": cabinet.t_max}
    for param, th in limits.items():
        assert th.warning is not None
        assert model.numeric(SZ07, param, 300) >= th.notice, param
        assert max(model.numeric(SZ07, param, t) for t in range(460)) < th.warning, param
    assert model.value(SZ07, "arc", 459) is False and model.value(SZ07, "arc", 470) is True


def test_s5_derating_before_the_breakdown_prevents_the_arc() -> None:
    model = PhysicalModel(S5, CONFIG.topology, CONFIG.simulator, np.random.default_rng(1))
    model.derate(SZ07, 70, 300)
    assert model.value(SZ07, "arc", 470) is False
    assert model.numeric(SZ07, "o3", 470) < CONFIG.rules.machine_indicators.o3.notice


def _model(**fields: object) -> PhysicalModel:
    scenario = Scenario.model_validate({"scenario_id": "T", "name": "test", "duration_s": 1000, **fields})
    return PhysicalModel(scenario, CONFIG.topology, CONFIG.simulator, np.random.default_rng(1))


def _asymmetry(currents: list[float]) -> float:
    return (max(currents) - min(currents)) / (sum(currents) / 3) * 100


def test_base_values_come_from_class_defaults_and_initial() -> None:
    model = _model(initial={"machines": {SZ07: {"t_body": 50.0}}, "zones": {"B1.zone": {"co": 3.0}}})
    assert model.value(SZ07, "t_body", 0) == 50.0
    assert model.value(SZ07, "o3", 0) == CONFIG.simulator.machine_defaults["cabinet"].o3
    assert model.value("B1.zone", "co", 0) == 3.0
    assert model.value("B2.R-12", "t_body", 0) == CONFIG.simulator.machine_defaults["battery_rack"].t_body
    assert model.value(SZ07, "arc", 0) is False


def test_linear_and_step_trajectories() -> None:
    model = _model(
        trajectories=[
            {"target": SZ07, "param": "o3", "keyframes": [[10, 20], [20, 40]]},
            {
                "target": SZ07,
                "param": "duty_state",
                "interp": "step",
                "keyframes": [[0, "idle"], [30, "overload"]],
            },
        ]
    )
    base_o3 = CONFIG.simulator.machine_defaults["cabinet"].o3
    assert model.value(SZ07, "o3", 5) == base_o3  # before the first keyframe
    assert model.value(SZ07, "o3", 15) == pytest.approx(30.0)
    assert model.value(SZ07, "o3", 99) == 40  # held after the last keyframe
    assert model.value(SZ07, "duty_state", 29.9) == "idle"
    assert model.value(SZ07, "duty_state", 30) == "overload"


def test_overrides_win_over_trajectories_and_latest_override_wins() -> None:
    model = _model(trajectories=[{"target": SZ07, "param": "co", "keyframes": [[0, 10], [100, 110]]}])
    model.set_param(SZ07, "co", 5.0, 20, "event")
    assert model.value(SZ07, "co", 50) == 5.0
    model.relax_param(SZ07, "co", 1.0, 10.0, 30, "effect")
    assert model.value(SZ07, "co", 30) == pytest.approx(5.0)
    assert model.value(SZ07, "co", 40) == pytest.approx(1.0 + 4.0 * math.exp(-1))
    assert model.value(SZ07, "co", 1000) == pytest.approx(1.0)


def test_effects_apply_to_their_targets() -> None:
    model = _model(
        effects={
            SZ07: {
                "on_suppress": [
                    {"param": "o3", "to": 25, "tau_s": 20},
                    {"target": "B1.zone", "set": {"smoke": 0.0}},
                ]
            }
        }
    )
    assert model.discharge(SZ07, 10.0)
    assert model.value(SZ07, "o3", 10.0 + 1e6) == pytest.approx(25.0)
    assert model.value("B1.zone", "smoke", 11) == 0.0


def test_electrical_model_asymmetry_derate_and_isolation() -> None:
    imbalance = {"target": "B1.M3", "param": "phase_imbalance_pct", "keyframes": [[0, 8.0]]}
    model = _model(trajectories=[imbalance])
    currents = model.currents("B1.M3", 0)
    assert _asymmetry(currents) == pytest.approx(8.0)

    full = sum(model.currents(SZ07, 0))
    model.derate(SZ07, 70, 1)
    assert sum(model.currents(SZ07, 1)) == pytest.approx(0.7 * full)

    model.set_param(SZ07, "arc", True, 2, "event")
    model.isolate(SZ07, 3)
    assert model.currents(SZ07, 3) == [0.0, 0.0, 0.0]
    assert model.value(SZ07, "arc", 3) is False
    assert model.value(SZ07, "i_leak", 3) == 0.0
    assert model.value(SZ07, "duty_state", 3) == "off"

    model.reset(SZ07)
    assert model.electrical[SZ07].derate_percent == 100
    assert sum(model.currents(SZ07, 4)) == pytest.approx(full)
    assert model.value(SZ07, "i_leak", 4) == CONFIG.simulator.machine_defaults["cabinet"].i_leak


def test_discharge_until_depleted() -> None:
    model = _model()
    left = model.electrical[SZ07].discharges_left
    for _ in range(left):
        assert model.discharge(SZ07, 1)
    assert not model.discharge(SZ07, 2)
    assert model.electrical[SZ07].discharges_left == 0


def test_hvac_containment_and_back() -> None:
    model = _model()
    default_v = CONFIG.simulator.zone_defaults.v_air
    model.set_hvac("B1", HvacMode.CONTAINMENT, 10)
    assert model.value("B1.zone", "hvac_mode", 10) == "containment"
    containment_v = CONFIG.simulator.hvac_containment.v_air
    assert model.value("B1.zone", "v_air", 10 + 1000) == pytest.approx(containment_v)
    model.set_hvac("B1", HvacMode.NORMAL, 20)
    assert model.value("B1.zone", "hvac_mode", 20) == HvacMode.NORMAL
    assert model.value("B1.zone", "v_air", 20) == default_v


def test_cutoff_isolates_every_machine_of_the_block() -> None:
    model = _model()
    model.cutoff("B1", 5)
    for machine in CONFIG.topology.blocks["B1"].machines:
        assert model.electrical[f"B1.{machine}"].isolated
    assert not model.electrical["B2.R-12"].isolated
