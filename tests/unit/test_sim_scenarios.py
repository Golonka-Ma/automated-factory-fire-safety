import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from firesafety.common.config import load_config
from firesafety.common.messages import FaultSpec
from firesafety.sim.scenario import (
    ExpectedItem,
    OperatorAction,
    Scenario,
    Trajectory,
    find_scenarios,
    load_scenario,
    load_scenario_by_id,
    validate_scenario,
)

ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = ROOT / "scenarios"
TOPOLOGY = load_config(ROOT / "config").topology


def test_all_scenarios_are_found_by_id() -> None:
    assert set(find_scenarios(SCENARIOS)) == {"S0", "S1", "S2", "S2-veto", "S3", "S4", "S5", "S6", "S7"}


def test_suites() -> None:
    suites = {sid: load_scenario(path).suite for sid, path in find_scenarios(SCENARIOS).items()}
    assert {sid for sid, suite in suites.items() if suite == "challenge"} == {"S5", "S6", "S7"}


@pytest.mark.parametrize("path", sorted(SCENARIOS.glob("*.json")), ids=lambda p: p.name)
def test_scenario_file_is_valid(path: Path) -> None:
    scenario = load_scenario(path)
    validate_scenario(scenario, TOPOLOGY)
    for item in scenario.expected.must:
        assert item.within is not None


def test_load_by_id_and_unknown_id() -> None:
    veto = load_scenario_by_id("S2-veto", SCENARIOS).operator[0]
    assert (veto.action, veto.t, veto.after_request_s) == ("veto", None, 10)
    with pytest.raises(KeyError):
        load_scenario_by_id("S99", SCENARIOS)


@pytest.mark.parametrize(
    "fields",
    [
        {"action": "veto"},
        {"t": 5, "after_request_s": 10, "action": "veto"},
        {"after_request_s": -1, "action": "veto"},
    ],
)
def test_operator_action_needs_one_trigger(fields: dict) -> None:
    with pytest.raises(ValidationError):
        OperatorAction.model_validate(fields)


def test_duplicate_scenario_ids_are_rejected(tmp_path: Path) -> None:
    for name in ("a.json", "b.json"):
        (tmp_path / name).write_text(json.dumps({"scenario_id": "X", "name": "x", "duration_s": 1}), "utf-8")
    with pytest.raises(ValueError):
        find_scenarios(tmp_path)


def _scenario(**fields: object) -> Scenario:
    return Scenario.model_validate({"scenario_id": "T", "name": "test", "duration_s": 100, **fields})


@pytest.mark.parametrize(
    "fields",
    [
        {"trajectories": [{"target": "B9.X", "param": "co", "keyframes": [[0, 1]]}]},
        {"trajectories": [{"target": "B1.SZ-07", "param": "v_air", "keyframes": [[0, 1]]}]},
        {"trajectories": [{"target": "B1.zone", "param": "t_body", "keyframes": [[0, 1]]}]},
        {"events": [{"t": 1, "target": "B1.workers", "set": {"arc": True}}]},
        {"faults": [{"node": "B1.SZ-07.G1", "type": "drift", "rate_per_min": 1}]},
        {"faults": [{"node": "B1.SZ-07.G1", "type": "drift", "quantity": "v_air", "rate_per_min": 1}]},
        {"faults": [{"node": "B1.zone.ZG1", "type": "stuck", "quantity": "o3", "value": 1}]},
        {"faults": [{"node": "B1.SZ-07.T1", "type": "drift", "quantity": "co", "rate_per_min": 1}]},
        {"faults": [{"node": "B1.SZ-07.E1", "type": "stuck", "value": 1}]},
        {"faults": [{"node": "B1.SZ-07.T9", "type": "dead"}]},
        {"expected": {"must": [{"type": "brief", "within": [200, 300]}]}},
        {
            "effects": {
                "B1.SZ-07": {"on_suppress": [{"target": "B1.zone", "param": "o3", "to": 1, "tau_s": 5}]}
            }
        },  # noqa: E501
    ],
)
def test_validation_rejects_inconsistent_scenarios(fields: dict) -> None:
    with pytest.raises(ValueError):
        validate_scenario(_scenario(**fields), TOPOLOGY)


def test_valid_minimal_scenario() -> None:
    scenario = _scenario(
        trajectories=[
            {"target": "B1.M3", "param": "duty_state", "interp": "step", "keyframes": [[0, "idle"]]}
        ],
        events=[{"t": 5, "target": "B2.workers", "set": {"man_down": "W-B2-1"}}],
        faults=[
            {"node": "B1.zone.AF1", "type": "link", "rssi_dbm": -90},
            {"node": "B1.M1.G1", "type": "drift", "quantity": "co", "rate_per_min": 1.5},
            {"node": "B1.zone.ZG2", "type": "stuck", "quantity": "smoke", "value": 1.5},
        ],
        operator=[{"after_request_s": 10, "action": "veto"}],
    )
    validate_scenario(scenario, TOPOLOGY)


def test_whole_node_faults_take_no_quantity() -> None:
    with pytest.raises(ValidationError):
        FaultSpec.model_validate({"node": "B1.M1.G1", "type": "dead", "quantity": "co"})


@pytest.mark.parametrize(
    "fields",
    [
        {"target": "B1.SZ-07", "param": "co", "keyframes": [[10, 1], [5, 2]]},
        {"target": "B1.SZ-07", "param": "co", "keyframes": [[0, "high"]]},
        {"target": "B1.SZ-07", "param": "duty_state", "keyframes": [[0, "running"]]},
        {"target": "B1.SZ-07", "param": "co", "keyframes": []},
    ],
)
def test_trajectory_model_rejects_bad_keyframes(fields: dict) -> None:
    with pytest.raises(ValidationError):
        Trajectory.model_validate(fields)


@pytest.mark.parametrize(
    "fields",
    [
        {"type": "zone_state"},
        {"type": "machine_level", "target": "B1.M1"},
        {"type": "verdict", "node": "B1.M1.T1"},
        {"type": "command", "within": [10, 5]},
    ],
)
def test_expected_item_rejects_missing_fields(fields: dict) -> None:
    with pytest.raises(ValidationError):
        ExpectedItem.model_validate(fields)


def test_must_items_need_a_window() -> None:
    with pytest.raises(ValidationError):
        _scenario(expected={"must": [{"type": "brief"}]})
