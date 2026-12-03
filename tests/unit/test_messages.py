import shutil
from pathlib import Path


import pytest
import yaml
from pydantic import ValidationError


from firesafety.common.config import (
    RULES_FILE,
    SIMULATOR_FILE,
    TOPOLOGY_FILE,
    Settings,
    Topology,
    load_config,
)
from firesafety.common.enums import DecisionEngine, MachineClass, NodeKind


CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


def test_default_config_loads() -> None:
    cfg = load_config(CONFIG_DIR)
    topo = cfg.topology
    assert set(topo.blocks) == {"B1", "B2"}
    assert {ref.ref for ref in topo.machines()} == {"B1.SZ-07", "B1.M1", "B1.M3", "B2.R-12", "B2.R-13"}
    assert cfg.rules.machine_classes[MachineClass.MOTOR].t_max.warning == 90
    assert cfg.rules.machine_indicators.h2.warning is None
    assert cfg.rules.plausible_range["temperature"] == (-40, 1200)
    assert cfg.simulator.dt_s == 0.5
    assert cfg.simulator.machine_defaults[MachineClass.CABINET].i_base == [15, 15, 15]


def test_topology_nodes() -> None:
    topo = load_config(CONFIG_DIR).topology
    nodes = topo.nodes()
    ids = [n.node_id for n in nodes]
    # 5 machines x (3 temperature + 1 gas + 1 energy) + 2 blocks x (2 zone gas + 2 airflow)
    assert len(nodes) == 33
    assert ids == sorted(ids)
    assert len(set(ids)) == len(ids)
    assert topo.node("B1.SZ-07.T1").kind == NodeKind.TEMPERATURE
    assert topo.node("B2.R-12.E1").kind == NodeKind.ENERGY
    zone_node = topo.node("B1.zone.ZG2")
    assert (zone_node.kind, zone_node.owner) == (NodeKind.ZONE_GAS, "zone")
    assert topo.node("B2.zone.AF1").kind == NodeKind.AIRFLOW
    with pytest.raises(KeyError):
        topo.node("B9.X.T1")


def test_neighbor_groups_are_machine_temperature_sensors() -> None:
    groups = load_config(CONFIG_DIR).topology.neighbor_groups()
    assert len(groups) == 5
    assert ["B1.M1.T1", "B1.M1.T2", "B1.M1.T3"] in groups
    assert all(len(group) == 3 for group in groups)


@pytest.mark.parametrize("file_name", [TOPOLOGY_FILE, RULES_FILE, SIMULATOR_FILE])
def test_unknown_key_is_rejected(tmp_path: Path, file_name: str) -> None:
    for name in (TOPOLOGY_FILE, RULES_FILE, SIMULATOR_FILE):
        shutil.copy(CONFIG_DIR / name, tmp_path / name)
    with (tmp_path / file_name).open("a", encoding="utf-8") as fh:
        fh.write("\nunexpected_key: 1\n")
    with pytest.raises(ValidationError):
        load_config(tmp_path)


def test_topology_rejects_unknown_neighbor() -> None:
    data = yaml.safe_load((CONFIG_DIR / TOPOLOGY_FILE).read_text(encoding="utf-8"))
    data["blocks"]["B1"]["neighbors"] = ["B9"]
    with pytest.raises(ValidationError):
        Topology.model_validate(data)


def test_settings_from_env() -> None:
    settings = Settings.from_env(
        {
            "MQTT_HOST": "mosquitto",
            "MQTT_PORT": "1884",
            "SIM_SPEED": "0.2",
            "LLM_MODEL": "",
            "RUNS_DIR": "out",
        }
    )
    assert settings.mqtt_host == "mosquitto"
    assert settings.mqtt_port == 1884
    assert settings.sim_speed == 0.2
    assert settings.llm_model is None
    assert settings.runs_dir == Path("out")
    assert settings.decision_engine == DecisionEngine.DETERMINISTIC
    assert settings.config_dir == Path("config")


def test_settings_defaults_and_validation() -> None:
    assert Settings.from_env({}).mqtt_host == "localhost"
    with pytest.raises(ValidationError):
        Settings.from_env({"SIM_SPEED": "50"})
    with pytest.raises(ValidationError):
        Settings.from_env({"DECISION_ENGINE": "magic"})
