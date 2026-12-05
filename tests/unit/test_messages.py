import uuid

import pytest
from pydantic import BaseModel, ValidationError

from firesafety.common import messages as m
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
from firesafety.common.envelope import Envelope, Measurement, make, new_envelope_fields

E = new_envelope_fields("test", 1.0, "S1-1-deterministic-20261203T120000")

SAMPLES: list[BaseModel] = [
    m.SimClockMessage(**E, scenario_id="S1", state=ClockState.RUNNING, speed=10.0),
    m.SimControl(
        **E, action=SimAction.LOAD, scenario_id="S1", seed=1, speed=10.0, load_run_id="S1-1-x-20261203T120000"
    ),
    m.SimTruth(**E, event="scenario_event", target="B1.SZ-07", data={"set": {"arc": True}}),
    m.SimReady(**E, component=ReadyComponent.RUNTIME),
    m.OperatorVeto(**E, request_id="A4-INC-B2-1"),
    m.OperatorReset(**E, target="B1"),
    m.RawTemperature(**E, value=45.1),
    m.RawGas(**E, co=3.0, co2=450.0, o3=20.0, h2=0.0, smoke=0.0),
    m.RawEnergy(
        **E,
        i=[15.0, 15.1, 14.9],
        u=[230.0, 231.0, 229.0],
        i_leak=4.0,
        arc=False,
        duty_state=DutyState.RUNNING,
    ),
    m.RawZoneGas(**E, co=1.0, h2=0.0, smoke=0.0),
    m.RawAirflow(**E, v_air=1.2, direction=90.0, hvac_mode=HvacMode.NORMAL),
    m.RawWorkers(**E, occupancy=3, at_assembly=0, man_down_ids=[]),
    m.Heartbeat(**E, alive=True, uptime_s=12.0, battery_pct=90.0),
    m.LinkQuality(**E, rssi_dbm=-60.0, packet_loss_pct=0.5),
    m.TemperatureReading(
        **E,
        sensors={
            "T1": m.TemperatureSensorReading(value=45.0, dT_dt=0.5),
            "T2": m.TemperatureSensorReading(value=None, out_of_range_30s=2),
        },
    ),
    m.EnergyReading(
        **E,
        i_rms=[15.0, 15.0, 15.0],
        u_rms=[230.0, 230.0, 230.0],
        phase_asymmetry=1.0,
        i_leak=4.0,
        arc_flag=False,
        duty_state=DutyState.RUNNING,
    ),
    m.GasReading(**E, sensors={"G1": m.GasSensorReading(co=3.0, co2=450.0, o3=20.0, h2=0.0, smoke=0.0)}),
    m.ZoneGasReading(**E, sensors={"ZG1": m.ZoneGasSensorReading(co=1.0, h2=0.0, smoke=0.0)}),
    m.AirflowReading(
        **E, sensors={"AF1": m.AirflowSensorReading(v_air=1.2, direction=90.0)}, hvac_mode=HvacMode.NORMAL
    ),
    m.WorkersStatus(**E, occupancy=3, at_assembly=0),
    m.Verdict(
        **E,
        verdict=HealthVerdict.QUARANTINED,
        reason="deviation 7.4 °C from neighbors for 5 s",
        quality=0.0,
        substitute_value=47.2,
        substitute_sources=["B1.M1.T2", "B1.M1.T3"],
    ),
    m.MachineStatus(
        **E,
        risk_level=RiskLevel.WARNING,
        fire_class_hint=FireClass.ELECTRICAL,
        reason="o3 and co above WARNING",
        risk_score=72,
        level_since=90.0,
        warning_groups=["o3", "co"],
        machine_sources=["machine_gas"],
        features=m.MachineFeatures(t_max=48.0, co=18.0, o3=140.0, duty_state=DutyState.RUNNING),
        discharges_left=2,
    ),
    m.ZoneStatus(
        **E,
        system_state=SystemState.PREVENTION,
        state_since=90.0,
        zone_risk=RiskLevel.WARNING,
        incident_id="INC-B1-1",
        fire_origin=m.FireOrigin(machine_id="SZ-07", confidence=0.67),
        confirmation={"SZ-07": ["machine_gas", "zone_gas"]},
        occupancy=3,
        actions=[m.ZoneAction(cmd="derate", target="B1.SZ-07", result=AckResult.DONE, sim_time=90.5)],
        reason="SZ-07 in WARNING",
    ),
    m.FactoryStatus(
        **E,
        system_state=SystemState.PREVENTION,
        blocks={"B1": SystemState.PREVENTION, "B2": SystemState.OBSERVATION},
        active_incidents=["INC-B1-1"],
    ),
    m.FactoryEmergency(
        **E,
        incident_id="INC-B2-1",
        evacuation_mode=EvacuationMode.PARTIAL,
        evacuate_blocks=["B2"],
        utilities={"B1": UtilityState.ACTIVE, "B2": UtilityState.CUTOFF},
        suppression_authority={"B1": SuppressionAuthority.ZONE, "B2": SuppressionAuthority.FACTORY},
    ),
    m.OperatorRequest(
        **E,
        request_id="A4-INC-B2-1",
        reason="propagation to B1",
        deadline_sim_time=300.0,
        state=RequestState.PENDING,
    ),
    m.Brief(
        **E,
        origin_and_spread="Fire origin: R-12 in B2 (LI_ION), detected at t=150s.",
        origin=m.BriefOrigin(block="B2", machine="R-12", fire_class=FireClass.LI_ION),
        affected_blocks=["B2"],
        energized_circuits=["B1"],
        hazmat_inventory=["Li-ion cells"],
        suppression_summary=[
            m.SuppressionSummaryItem(
                machine="R-12", agent=SuppressionAgentKind.WATER_MIST, discharges_used=2, discharges_left=0
            )
        ],
    ),
    m.Command(
        **E,
        authority_level=AuthorityLevel.A2,
        params={"percent": 70},
        reason="WARNING",
        incident_id="INC-B1-1",
    ),
    m.Ack(**E, cmd_msg_id=E["msg_id"], result=AckResult.DONE),
    m.SuppressionReport(
        **E,
        target="B2.R-12",
        ordered_by="zone.B2",
        agent=SuppressionAgentKind.WATER_MIST,
        suppression_state=SuppressionState.DISCHARGED,
        discharges_left=1,
    ),
    m.EvacuationReport(
        **E, evacuation_mode=EvacuationMode.PARTIAL, blocks=["B2"], avoid_blocks=["B2"], persons_to_evacuate=1
    ),
    m.DecisionTrace(
        **E,
        engine=DecisionEngine.DETERMINISTIC,
        trigger="machine_status",
        sim_time_triggered=90.0,
        sim_time_applied=90.0,
        wall_ms=0.4,
        context={"block_id": "B1"},
        proposal={"next_state": "PREVENTION"},
        llm=m.LlmTraceInfo(model="qwen2.5:7b", prompt_hash="abc123"),
    ),
]


def _sample_id(message: BaseModel) -> str:
    return type(message).__name__


@pytest.mark.parametrize("message", SAMPLES, ids=_sample_id)
def test_round_trip(message: BaseModel) -> None:
    restored = type(message).model_validate_json(message.model_dump_json())
    assert restored == message


@pytest.mark.parametrize("message", SAMPLES, ids=_sample_id)
def test_extra_field_is_rejected(message: BaseModel) -> None:
    data = message.model_dump(mode="json")
    data["unexpected"] = 1
    with pytest.raises(ValidationError):
        type(message).model_validate(data)


def test_every_payload_model_has_a_sample() -> None:
    payload_models = {
        obj
        for obj in vars(m).values()
        if isinstance(obj, type) and issubclass(obj, Envelope) and obj not in (Envelope, Measurement)
    }
    assert payload_models == {type(s) for s in SAMPLES}


def test_raw_sample_union_selects_model_by_kind() -> None:
    data = {
        **E,
        "kind": "energy",
        "i": [1, 1, 1],
        "u": [230, 230, 230],
        "i_leak": 1,
        "arc": True,
        "duty_state": "running",
    }
    sample = m.RAW_SAMPLE_ADAPTER.validate_python(data)
    assert isinstance(sample, m.RawEnergy)
    assert sample.arc is True


def test_raw_energy_needs_three_phases() -> None:
    with pytest.raises(ValidationError):
        m.RawEnergy(**E, i=[1.0, 1.0], u=[230.0] * 3, i_leak=1.0, arc=False, duty_state=DutyState.OFF)


def test_msg_id_must_be_a_uuid() -> None:
    with pytest.raises(ValidationError):
        m.SimReady(**{**E, "msg_id": "not-a-uuid"}, component=ReadyComponent.RECORDER)
    browser_id = str(uuid.uuid4())
    assert m.SimReady(**{**E, "msg_id": browser_id}, component=ReadyComponent.RECORDER).msg_id == browser_id


def test_make_fills_envelope_with_uuid7() -> None:
    msg = make(m.SimReady, src="runtime", sim_time=0.0, run_id="", component=ReadyComponent.RUNTIME)
    assert uuid.UUID(msg.msg_id).version == 7
    assert msg.src == "runtime"
    assert msg.schema_ver == "1"
    assert msg.ts.endswith("Z")


@pytest.mark.parametrize(
    "fields",
    [
        {"type": FaultType.DRIFT},
        {"type": FaultType.SPIKES, "low": 50, "high": 150},
        {"type": FaultType.STUCK},
        {"type": FaultType.LINK},
        {"type": FaultType.DEAD, "t": 10, "until": 5},
    ],
)
def test_fault_spec_rejects_missing_params(fields: dict) -> None:
    with pytest.raises(ValidationError):
        m.FaultSpec(node="B1.M1.T1", **fields)


def test_fault_spec_accepts_valid_faults() -> None:
    m.FaultSpec(node="B1.M1.T1", type=FaultType.DRIFT, t=60, until=300, rate_per_min=1.0)
    m.FaultSpec(node="B1.M1.T1", type=FaultType.SPIKES, low=50, high=150, probability=0.9)
    m.FaultSpec(node="B1.M1.T1", type=FaultType.DEAD, t=60)
    m.FaultSpec(node="B1.zone.AF1", type=FaultType.LINK, rssi_dbm=-90)


@pytest.mark.parametrize(
    "fields",
    [
        {"action": SimAction.LOAD},
        {"action": SimAction.SET_SPEED},
        {"action": SimAction.INJECT_FAULT},
        {"action": SimAction.SET_SPEED, "speed": 50.0},
    ],
)
def test_sim_control_validates_action_params(fields: dict) -> None:
    with pytest.raises(ValidationError):
        m.SimControl(**E, **fields)
