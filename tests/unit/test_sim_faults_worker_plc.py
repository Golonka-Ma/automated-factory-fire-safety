from pathlib import Path

import numpy as np
import pytest

from firesafety.common import topics
from firesafety.common.config import load_config
from firesafety.common.enums import AckResult, AuthorityLevel, FaultType
from firesafety.common.envelope import make
from firesafety.common.messages import Command, FaultSpec
from firesafety.sim.faults import FaultBook
from firesafety.sim.physics import PhysicalModel
from firesafety.sim.plc import MockPlc
from firesafety.sim.scenario import Scenario
from firesafety.sim.sensors import SensorModel
from firesafety.sim.workers import WorkerModel

ROOT = Path(__file__).resolve().parents[2]
CONFIG = load_config(ROOT / "config")
NODE = "B1.M1.T1"


#  faults --


def test_drift_grows_until_until_then_stays() -> None:
    book = FaultBook([FaultSpec(node=NODE, type=FaultType.DRIFT, t=60, until=300, rate_per_min=1.0)])
    rng = np.random.default_rng(0)
    assert book.apply_value(NODE, 40.0, 30, rng) == 40.0
    assert book.apply_value(NODE, 40.0, 120, rng) == pytest.approx(41.0)
    assert book.apply_value(NODE, 40.0, 600, rng) == pytest.approx(44.0)
    assert book.apply_value("B1.M1.T2", 40.0, 600, rng) == 40.0


def test_spikes_and_stuck() -> None:
    rng = np.random.default_rng(0)
    always = FaultBook([FaultSpec(node=NODE, type=FaultType.SPIKES, t=0, low=50, high=150, probability=1.0)])
    never = FaultBook([FaultSpec(node=NODE, type=FaultType.SPIKES, t=0, low=50, high=150, probability=0.0)])
    assert all(50 <= always.apply_value(NODE, 40.0, 10, rng) <= 150 for _ in range(20))
    assert all(never.apply_value(NODE, 40.0, 10, rng) == 40.0 for _ in range(20))
    stuck = FaultBook([FaultSpec(node=NODE, type=FaultType.STUCK, t=10, until=20, value=20.0)])
    assert stuck.apply_value(NODE, 40.0, 15, rng) == 20.0
    assert stuck.apply_value(NODE, 40.0, 25, rng) == 40.0


def test_gas_fault_changes_only_its_quantity() -> None:
    gas = next(node for node in CONFIG.topology.nodes() if node.node_id == "B1.M1.G1")
    scenario = Scenario.model_validate({"scenario_id": "T", "name": "t", "duration_s": 100})
    drift = FaultSpec(node=gas.node_id, type=FaultType.DRIFT, t=0, quantity="co", rate_per_min=6.0)
    samples = []
    for book in (FaultBook(), FaultBook([drift])):
        rng = np.random.default_rng(3)
        model = PhysicalModel(scenario, CONFIG.topology, CONFIG.simulator, rng)
        samples.append(SensorModel(CONFIG.simulator, rng).sample(gas, model, book, 30.0))
    clean, faulty = samples
    assert faulty["co"] == pytest.approx(clean["co"] + 3.0)
    assert {q: v for q, v in faulty.items() if q != "co"} == {q: v for q, v in clean.items() if q != "co"}
    assert FaultBook([drift]).apply_value(gas.node_id, 40.0, 30.0, rng) == 40.0  # no quantity: unaffected


def test_dead_and_link_faults() -> None:
    book = FaultBook(
        [
            FaultSpec(node=NODE, type=FaultType.DEAD, t=60, until=120),
            FaultSpec(node="B1.zone.AF1", type=FaultType.LINK, t=0, rssi_dbm=-95),
        ]
    )
    assert not book.is_dead(NODE, 59)
    assert book.is_dead(NODE, 60)
    assert not book.is_dead(NODE, 120)
    assert book.link_override("B1.zone.AF1", 5) == {"rssi_dbm": -95}
    assert book.link_override(NODE, 5) == {}
    assert [f.type for f in book.activated_between(50, 60)] == [FaultType.DEAD]
    assert book.activated_between(60, 70) == []


#  workers -


def test_workers_evacuate_in_batches_and_man_down_stays() -> None:
    workers = WorkerModel(CONFIG.topology, {"B1": 5}, CONFIG.simulator.workers)
    assert workers.status("B1") == (5, 0, [])
    assert workers.status("B2")[0] == CONFIG.topology.blocks["B2"].occupancy
    workers.set_man_down("W-B1-1")
    workers.set_evacuating(["B1"], now=100)
    workers.step(102)
    assert workers.status("B1")[:2] == (5, 0)  # first batch after one period
    workers.step(105)
    assert workers.status("B1") == (3, 2, ["W-B1-1"])
    for t in (110, 115, 120):
        workers.step(t)
    assert workers.status("B1") == (1, 4, ["W-B1-1"])


#  mock PLC


def _plc() -> tuple[PhysicalModel, MockPlc]:
    scenario = Scenario.model_validate({"scenario_id": "T", "name": "test", "duration_s": 100})
    model = PhysicalModel(scenario, CONFIG.topology, CONFIG.simulator, np.random.default_rng(1))
    return model, MockPlc(model, delay_s=0.5)


def _command(**params: object) -> Command:
    return make(
        Command,
        src="zone.B1",
        sim_time=0.0,
        run_id="r",
        authority_level=AuthorityLevel.A2,
        params=dict(params),
        reason="test",
    )


def _apply(plc: MockPlc, topic: str, command: Command, now: float = 10.0) -> tuple[AckResult, str]:
    plc.submit(topic, command, now)
    assert plc.due(now) == []
    (pending,) = plc.due(now + 0.5)
    return plc.apply(pending, now + 0.5)


def test_plc_derate_and_rejections() -> None:
    model, plc = _plc()
    full = sum(model.currents("B1.SZ-07", 0))
    result, _ = _apply(plc, topics.cmd_machine("B1", "SZ-07", "derate"), _command(percent=70))
    assert result == AckResult.DONE
    assert sum(model.currents("B1.SZ-07", 11)) == pytest.approx(0.7 * full)
    assert _apply(plc, topics.cmd_machine("B1", "SZ-07", "derate"), _command(percent=0))[0] != AckResult.DONE
    assert _apply(plc, topics.cmd_machine("B1", "XX", "isolate"), _command())[0] == AckResult.REJECTED
    assert _apply(plc, topics.cmd_machine("B1", "SZ-07", "isolate"), _command())[0] == AckResult.DONE
    derate = topics.cmd_machine("B1", "SZ-07", "derate")
    assert _apply(plc, derate, _command(percent=50))[0] == AckResult.REJECTED
    assert _apply(plc, topics.cmd_machine("B1", "SZ-07", "reset"), _command())[0] == AckResult.DONE
    assert sum(model.currents("B1.SZ-07", 20)) == pytest.approx(full)


def test_plc_discharge_hvac_and_cutoff() -> None:
    model, plc = _plc()
    discharge = topics.act_discharge("B2", "R-12")
    for _ in range(model.electrical["B2.R-12"].discharges_left):
        assert _apply(plc, discharge, _command(agent="WATER_MIST"))[0] == AckResult.DONE
    result, detail = _apply(plc, discharge, _command(agent="WATER_MIST"))
    assert (result, detail) == (AckResult.REJECTED, "agent_depleted")

    assert _apply(plc, topics.cmd_hvac_mode("B1"), _command(mode="sideways"))[0] == AckResult.REJECTED
    assert _apply(plc, topics.cmd_hvac_mode("B1"), _command(mode="containment"))[0] == AckResult.DONE
    assert model.value("B1.zone", "hvac_mode", 11) == "containment"

    assert _apply(plc, topics.cmd_utilities_cutoff("B2"), _command())[0] == AckResult.DONE
    assert model.electrical["B2.R-13"].isolated
