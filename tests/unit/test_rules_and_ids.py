from datetime import UTC, datetime
from pathlib import Path


import pytest


from firesafety.common import ids
from firesafety.common.config import load_config
from firesafety.common.enums import (
    MachineClass,
    RiskLevel,
    SystemState,
    at_least,
    max_level,
    rank,
)
from firesafety.common.messages import MachineFeatures
from firesafety.common.rules import exceedance


RULES = load_config(Path(__file__).resolve().parents[2] / "config").rules


def test_exceedance_without_features_is_zero() -> None:
    assert exceedance(MachineFeatures(), RULES, MachineClass.CABINET) == 0.0


def test_exceedance_takes_the_highest_ratio() -> None:
    features = MachineFeatures(t_max=30.0, o3=180.0, co=15.0)  # 0.5, 1.5, 1.0 for a cabinet
    assert exceedance(features, RULES, MachineClass.CABINET) == pytest.approx(1.5)


def test_exceedance_uses_critical_h2() -> None:
    assert exceedance(MachineFeatures(h2=25.0), RULES, MachineClass.BATTERY_RACK) == pytest.approx(0.5)


def test_exceedance_depends_on_machine_class() -> None:
    features = MachineFeatures(t_max=90.0)
    assert exceedance(features, RULES, MachineClass.MOTOR) == pytest.approx(1.0)
    assert exceedance(features, RULES, MachineClass.CABINET) == pytest.approx(1.5)


def test_exceedance_ignores_negative_values() -> None:
    assert exceedance(MachineFeatures(dT_dt_max=-3.0), RULES, MachineClass.MOTOR) == 0.0


def test_level_ordering_helpers() -> None:
    assert rank(RiskLevel.NORMAL) < rank(RiskLevel.CRITICAL)
    # String comparison would say "CRITICAL" < "NORMAL"; the helpers use declaration order.
    assert max_level(RiskLevel.NOTICE, RiskLevel.CRITICAL, RiskLevel.NORMAL) == RiskLevel.CRITICAL
    assert max_level(SystemState.PREVENTION, SystemState.OBSERVATION) == SystemState.PREVENTION
    assert at_least(RiskLevel.WARNING, RiskLevel.WARNING)
    assert not at_least(RiskLevel.NOTICE, RiskLevel.WARNING)
    with pytest.raises(TypeError):
        at_least(RiskLevel.WARNING, SystemState.PREVENTION)
    with pytest.raises(ValueError):
        max_level()


def test_id_formats() -> None:
    when = datetime(2026, 12, 3, 12, 30, 5, tzinfo=UTC)
    assert ids.run_id("S1", 3, "deterministic", when) == "S1-3-deterministic-20261203T123005"
    assert ids.run_id("S2-veto", 1, when=when) == "S2-veto-1-20261203T123005"
    assert ids.incident_id("B1", 2) == "INC-B1-2"
    assert ids.worker_id("B2", 1) == "W-B2-1"
    assert ids.node_id("B1", "SZ-07", "T1") == "B1.SZ-07.T1"
    assert ids.parse_node_id("B1.zone.ZG1") == ("B1", "zone", "ZG1")
    assert ids.machine_ref("B1", "SZ-07") == "B1.SZ-07"
    assert ids.parse_machine_ref("B2.R-12") == ("B2", "R-12")
    assert ids.reader_agent_id("temperature", "B1", "SZ-07") == "reader.temperature.B1.SZ-07"
    assert ids.machine_agent_id("B1", "M3") == "machine.B1.M3"
    assert ids.zone_agent_id("B2") == "zone.B2"


@pytest.mark.parametrize("bad", ["B1.M1", "B1..T1", "B1.M1.T1.x"])
def test_parse_node_id_rejects_bad_ids(bad: str) -> None:
    with pytest.raises(ValueError):
        ids.parse_node_id(bad)


@pytest.mark.parametrize("bad", ["B1", ".SZ-07", "B1.", "B1.M1.T1"])
def test_parse_machine_ref_rejects_bad_refs(bad: str) -> None:
    with pytest.raises(ValueError):
        ids.parse_machine_ref(bad)
