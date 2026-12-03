import pytest


from firesafety.common import messages as m
from firesafety.common import topics as t
from firesafety.common.enums import ReadyComponent
from firesafety.common.envelope import new_envelope_fields
from firesafety.common.topics import TopicKind


PARSE_CASES = [
    (t.SIM_CLOCK, TopicKind.SIM_CLOCK, {}),
    (t.SIM_CONTROL, TopicKind.SIM_CONTROL, {}),
    (t.SIM_TRUTH, TopicKind.SIM_TRUTH, {}),
    (t.SIM_READY, TopicKind.SIM_READY, {}),
    (t.OPERATOR_VETO, TopicKind.OPERATOR_VETO, {}),
    (t.OPERATOR_RESET, TopicKind.OPERATOR_RESET, {}),
    (t.FACTORY_STATUS, TopicKind.FACTORY_STATUS, {}),
    (t.FACTORY_EMERGENCY, TopicKind.FACTORY_EMERGENCY, {}),
    (t.FACTORY_OPERATOR_REQUEST, TopicKind.OPERATOR_REQUEST, {}),
    (t.EMERGENCY_SUPPRESSION, TopicKind.EMERGENCY_SUPPRESSION, {}),
    (t.EMERGENCY_EVACUATION, TopicKind.EMERGENCY_EVACUATION, {}),
    (t.raw_node("B1", "B1.SZ-07.T1"), TopicKind.RAW_NODE, {"block": "B1", "node": "B1.SZ-07.T1"}),
    (t.raw_workers("B2"), TopicKind.RAW_WORKERS, {"block": "B2"}),
    (t.health_heartbeat("B1.M1.T1"), TopicKind.HEALTH, {"node": "B1.M1.T1", "aspect": "heartbeat"}),
    (t.health_link("B1.zone.AF1"), TopicKind.HEALTH, {"node": "B1.zone.AF1", "aspect": "link"}),
    (t.health_verdict("B1.M1.T1"), TopicKind.HEALTH, {"node": "B1.M1.T1", "aspect": "verdict"}),
    (
        t.machine_reading("B1", "SZ-07", "temperature"),
        TopicKind.MACHINE_READING,
        {"block": "B1", "machine": "SZ-07", "aspect": "temperature"},
    ),
    (t.machine_reading("B1", "M3", "energy"), TopicKind.MACHINE_READING, {"aspect": "energy"}),
    (t.machine_reading("B2", "R-12", "gases"), TopicKind.MACHINE_READING, {"aspect": "gases"}),
    (t.machine_status("B1", "SZ-07"), TopicKind.MACHINE_STATUS, {"block": "B1", "machine": "SZ-07"}),
    (t.zone_gases("B1"), TopicKind.ZONE_GASES, {"block": "B1"}),
    (t.airflow("B1"), TopicKind.AIRFLOW, {"block": "B1"}),
    (t.workers("B2"), TopicKind.WORKERS, {"block": "B2"}),
    (t.block_status("B2"), TopicKind.BLOCK_STATUS, {"block": "B2"}),
    (t.factory_brief("INC-B2-1"), TopicKind.BRIEF, {"incident_id": "INC-B2-1"}),
    (
        t.cmd_machine("B1", "SZ-07", "isolate"),
        TopicKind.CMD,
        {"block": "B1", "machine": "SZ-07", "subject": "machine", "action": "isolate"},
    ),
    (t.cmd_hvac_mode("B1"), TopicKind.CMD, {"block": "B1", "subject": "hvac", "action": "mode"}),
    (
        t.cmd_utilities_cutoff("B2"),
        TopicKind.CMD,
        {"block": "B2", "subject": "utilities", "action": "cutoff"},
    ),
    (
        t.act_discharge("B2", "R-12"),
        TopicKind.ACT,
        {"block": "B2", "machine": "R-12", "subject": "machine", "action": "discharge"},
    ),
    (
        t.ack_for(t.cmd_machine("B1", "SZ-07", "derate")),
        TopicKind.ACK,
        {"block": "B1", "machine": "SZ-07", "action": "derate"},
    ),
    (t.ack_for(t.cmd_utilities_cutoff("B2")), TopicKind.ACK, {"block": "B2", "subject": "utilities"}),
    (t.trace("zone.B1"), TopicKind.TRACE, {"agent_id": "zone.B1"}),
]


@pytest.mark.parametrize(("topic", "kind", "fields"), PARSE_CASES, ids=[c[0] for c in PARSE_CASES])
def test_parse(topic: str, kind: TopicKind, fields: dict) -> None:
    info = t.parse(topic)
    assert info.kind == kind
    for name, value in fields.items():
        assert getattr(info, name) == value


def test_ack_topic_round_trip() -> None:
    cmd = t.cmd_machine("B1", "SZ-07", "isolate")
    ack = t.ack_for(cmd)
    assert ack == "ack/cmd/block/B1/machine/SZ-07/isolate"
    assert t.original_of_ack(ack) == cmd
    original = t.parse(ack).original
    assert original is not None
    assert original.kind == TopicKind.CMD
    assert t.ack_for(t.act_discharge("B2", "R-12")) == "ack/act/block/B2/machine/R-12/discharge"


@pytest.mark.parametrize(
    "topic",
    [
        "foo/bar",
        "block/B1/machine/M1/unknown",
        "cmd/block/B1/hvac/other",
        "act/block/B1/hvac/mode",
        "ack/foo",
        "ack/sim/clock",
        "health/B1.M1.T1/other",
        "raw/block/B1",
    ],
)
def test_parse_rejects_unknown_topics(topic: str) -> None:
    with pytest.raises(ValueError):
        t.parse(topic)


def test_builders_reject_bad_segments() -> None:
    with pytest.raises(ValueError):
        t.raw_node("B1", "a/b")
    with pytest.raises(ValueError):
        t.machine_status("B1", "+")
    with pytest.raises(ValueError):
        t.machine_reading("B1", "M1", "status")
    with pytest.raises(ValueError):
        t.health("B1.M1.T1", "other")
    with pytest.raises(ValueError):
        t.ack_for(t.SIM_CLOCK)


@pytest.mark.parametrize(
    ("pattern", "topic", "expected"),
    [
        ("#", "a/b", True),
        ("a/b", "a/b", True),
        ("a/b", "a", False),
        ("a/+", "a/b", True),
        ("a/+", "a/b/c", False),
        ("a/#", "a", True),
        ("a/#", "a/b/c", True),
        ("+/b", "a/b", True),
        ("block/+/machine/+/status", "block/B1/machine/SZ-07/status", True),
        ("block/+/machine/+/status", "block/B1/machine/SZ-07/energy", False),
        ("health/+/verdict", "health/B1.M1.T1/heartbeat", False),
        ("block/+/status", "block/B1/machine/M1/status", False),
    ],
)
def test_matches(pattern: str, topic: str, expected: bool) -> None:
    assert t.matches(pattern, topic) is expected


@pytest.mark.parametrize(
    ("topic", "qos"),
    [
        (t.cmd_machine("B1", "SZ-07", "isolate"), 1),
        (t.ack_for(t.cmd_hvac_mode("B1")), 1),
        (t.act_discharge("B2", "R-12"), 1),
        (t.OPERATOR_VETO, 1),
        (t.OPERATOR_RESET, 1),
        (t.SIM_CONTROL, 1),
        (t.FACTORY_EMERGENCY, 1),
        (t.FACTORY_OPERATOR_REQUEST, 1),
        (t.SIM_CLOCK, 0),
        (t.SIM_READY, 0),
        (t.raw_node("B1", "B1.SZ-07.T1"), 0),
        (t.block_status("B1"), 0),
        (t.FACTORY_STATUS, 0),
        (t.trace("zone.B1"), 0),
    ],
)
def test_qos(topic: str, qos: int) -> None:
    assert t.qos_for(topic) == qos


def test_decode_selects_model_by_topic() -> None:
    env = new_envelope_fields("B1.SZ-07.T1", 1.0, "run")
    sample = t.decode(t.raw_node("B1", "B1.SZ-07.T1"), {**env, "kind": "temperature", "value": 41.5})
    assert isinstance(sample, m.RawTemperature)

    ready = m.SimReady(**new_envelope_fields("runtime", 0.0, ""), component=ReadyComponent.RUNTIME)
    decoded = t.decode(t.SIM_READY, ready.model_dump_json().encode())
    assert decoded == ready


def test_decode_rejects_unknown_topic_and_wrong_model() -> None:
    ready = m.SimReady(**new_envelope_fields("runtime", 0.0, ""), component=ReadyComponent.RUNTIME)
    with pytest.raises(ValueError):
        t.decode("foo/bar", ready.model_dump(mode="json"))
    with pytest.raises(ValueError):
        t.decode(t.block_status("B1"), ready.model_dump(mode="json"))


def test_every_registered_pattern_covers_a_parsable_topic() -> None:
    examples = [case[0] for case in PARSE_CASES]
    for pattern, _model in t.TOPIC_MODELS:
        matching = [topic for topic in examples if t.matches(pattern, topic)]
        assert matching, f"no example topic for pattern {pattern}"
