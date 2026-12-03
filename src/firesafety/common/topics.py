"""MQTT topic builders, subscription patterns, parser, QoS rules and payload decoding.
Topic strings MUST be built only with the helpers of this module (docs/MQTT_CONTRACTS.md §1).
"""

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, TypeAdapter

from firesafety.common import messages as m

# fixed topics
SIM_CLOCK = "sim/clock"
SIM_CONTROL = "sim/control"
SIM_TRUTH = "sim/truth"
SIM_READY = "sim/ready"
OPERATOR_VETO = "operator/veto"
OPERATOR_RESET = "operator/reset"
FACTORY_STATUS = "factory/status"
FACTORY_EMERGENCY = "factory/emergency"
FACTORY_OPERATOR_REQUEST = "factory/operator/request"
EMERGENCY_SUPPRESSION = "emergency/suppression"
EMERGENCY_EVACUATION = "emergency/evacuation"

MACHINE_DOMAINS = ("temperature", "energy", "gases")
HEALTH_ASPECTS = ("heartbeat", "link", "verdict")


def _seg(value: str) -> str:
    """Validate one topic segment (no empty values, no separators or wildcards)."""
    if not value or any(ch in value for ch in "/+#"):
        raise ValueError(f"invalid topic segment: {value!r}")
    return value


# builders
def raw_node(block: str, node: str) -> str:
    return f"raw/block/{_seg(block)}/node/{_seg(node)}"


def raw_workers(block: str) -> str:
    return f"raw/block/{_seg(block)}/workers"


def health(node: str, aspect: str) -> str:
    if aspect not in HEALTH_ASPECTS:
        raise ValueError(f"unknown health aspect: {aspect!r}")
    return f"health/{_seg(node)}/{aspect}"


def health_heartbeat(node: str) -> str:
    return health(node, "heartbeat")


def health_link(node: str) -> str:
    return health(node, "link")


def health_verdict(node: str) -> str:
    return health(node, "verdict")


def machine_reading(block: str, machine: str, domain: str) -> str:
    if domain not in MACHINE_DOMAINS:
        raise ValueError(f"unknown machine domain: {domain!r}")
    return f"block/{_seg(block)}/machine/{_seg(machine)}/{domain}"


def machine_status(block: str, machine: str) -> str:
    return f"block/{_seg(block)}/machine/{_seg(machine)}/status"


def zone_gases(block: str) -> str:
    return f"block/{_seg(block)}/zone/gases"


def airflow(block: str) -> str:
    return f"block/{_seg(block)}/airflow"


def workers(block: str) -> str:
    return f"block/{_seg(block)}/workers"


def block_status(block: str) -> str:
    return f"block/{_seg(block)}/status"


def factory_brief(incident_id: str) -> str:
    return f"factory/brief/{_seg(incident_id)}"


def cmd_machine(block: str, machine: str, action: str) -> str:
    """`cmd/block/<b>/machine/<m>/<action>`; action: derate, isolate, reset, suppress."""
    return f"cmd/block/{_seg(block)}/machine/{_seg(machine)}/{_seg(action)}"


def cmd_hvac_mode(block: str) -> str:
    return f"cmd/block/{_seg(block)}/hvac/mode"


def cmd_utilities_cutoff(block: str) -> str:
    return f"cmd/block/{_seg(block)}/utilities/cutoff"


def act_discharge(block: str, machine: str) -> str:
    return f"act/block/{_seg(block)}/machine/{_seg(machine)}/discharge"


def ack_for(topic: str) -> str:
    """Acknowledgement topic of a `cmd/` or `act/` topic: `ack/` + the full original topic."""
    if not (topic.startswith("cmd/") or topic.startswith("act/")):
        raise ValueError(f"only cmd/ and act/ topics are acknowledged: {topic!r}")
    return f"ack/{topic}"


def original_of_ack(ack_topic: str) -> str:
    if not ack_topic.startswith("ack/"):
        raise ValueError(f"not an ack topic: {ack_topic!r}")
    return ack_topic[len("ack/") :]


def trace(agent_id: str) -> str:
    return f"trace/{_seg(agent_id)}"


# subscription patterns
ALL = "#"
RAW_ALL = "raw/#"
HEALTH_HEARTBEAT_ALL = "health/+/heartbeat"
HEALTH_LINK_ALL = "health/+/link"
HEALTH_VERDICT_ALL = "health/+/verdict"
MACHINE_READINGS_ALL = "block/+/machine/+/+"
MACHINE_STATUS_ALL = "block/+/machine/+/status"
BLOCK_STATUS_ALL = "block/+/status"
WORKERS_ALL = "block/+/workers"
FACTORY_ALL = "factory/#"
FACTORY_BRIEF_ALL = "factory/brief/+"
CMD_ALL = "cmd/#"
ACT_ALL = "act/#"
ACK_ALL = "ack/#"
CMD_SUPPRESS_ALL = "cmd/block/+/machine/+/suppress"
ACK_ACT_ALL = "ack/act/#"
EMERGENCY_ALL = "emergency/#"
TRACE_ALL = "trace/+"


def machine_commands(block: str, machine: str) -> str:
    """Every command addressed to one machine."""
    return f"cmd/block/{_seg(block)}/machine/{_seg(machine)}/+"


def block_machine_statuses(block: str) -> str:
    """Statuses of every machine of one block."""
    return f"block/{_seg(block)}/machine/+/status"


def machine_acks(block: str, machine: str) -> str:
    """Acks of every command addressed to one machine."""
    return f"ack/cmd/block/{_seg(block)}/machine/{_seg(machine)}/#"


def block_cmd_acks(block: str) -> str:
    """Acks of every command addressed to a block or its machines."""
    return f"ack/cmd/block/{_seg(block)}/#"


def matches(pattern: str, topic: str) -> bool:
    """MQTT wildcard matching (`+` = one level, `#` = this level and everything below, also the parent)."""
    p_parts = pattern.split("/")
    t_parts = topic.split("/")
    for i, seg in enumerate(p_parts):
        if seg == "#":
            return True
        if i >= len(t_parts):
            return False
        if seg != "+" and seg != t_parts[i]:
            return False
    return len(p_parts) == len(t_parts)


# QoS
_QOS1_PREFIXES = ("cmd/", "ack/", "act/", "operator/")
_QOS1_TOPICS = {SIM_CONTROL, FACTORY_EMERGENCY, FACTORY_OPERATOR_REQUEST}


def qos_for(topic: str) -> int:
    """QoS of a topic (docs/MQTT_CONTRACTS.md §1)."""
    return 1 if topic.startswith(_QOS1_PREFIXES) or topic in _QOS1_TOPICS else 0


# parser
class TopicKind(StrEnum):
    SIM_CLOCK = "sim_clock"
    SIM_CONTROL = "sim_control"
    SIM_TRUTH = "sim_truth"
    SIM_READY = "sim_ready"
    OPERATOR_VETO = "operator_veto"
    OPERATOR_RESET = "operator_reset"
    RAW_NODE = "raw_node"
    RAW_WORKERS = "raw_workers"
    HEALTH = "health"
    MACHINE_READING = "machine_reading"
    MACHINE_STATUS = "machine_status"
    ZONE_GASES = "zone_gases"
    AIRFLOW = "airflow"
    WORKERS = "workers"
    BLOCK_STATUS = "block_status"
    FACTORY_STATUS = "factory_status"
    FACTORY_EMERGENCY = "factory_emergency"
    OPERATOR_REQUEST = "operator_request"
    BRIEF = "brief"
    CMD = "cmd"
    ACT = "act"
    ACK = "ack"
    EMERGENCY_SUPPRESSION = "emergency_suppression"
    EMERGENCY_EVACUATION = "emergency_evacuation"
    TRACE = "trace"


@dataclass(frozen=True)
class TopicInfo:
    """Parsed topic. `subject` of cmd/act topics is `machine`, `hvac` or `utilities`; `aspect` is the
    health aspect or the machine reading domain; `original` is the acknowledged topic for acks."""

    kind: TopicKind
    block: str | None = None
    machine: str | None = None
    node: str | None = None
    aspect: str | None = None
    subject: str | None = None
    action: str | None = None
    incident_id: str | None = None
    agent_id: str | None = None
    original: "TopicInfo | None" = None


_FIXED: dict[str, TopicKind] = {
    SIM_CLOCK: TopicKind.SIM_CLOCK,
    SIM_CONTROL: TopicKind.SIM_CONTROL,
    SIM_TRUTH: TopicKind.SIM_TRUTH,
    SIM_READY: TopicKind.SIM_READY,
    OPERATOR_VETO: TopicKind.OPERATOR_VETO,
    OPERATOR_RESET: TopicKind.OPERATOR_RESET,
    FACTORY_STATUS: TopicKind.FACTORY_STATUS,
    FACTORY_EMERGENCY: TopicKind.FACTORY_EMERGENCY,
    FACTORY_OPERATOR_REQUEST: TopicKind.OPERATOR_REQUEST,
    EMERGENCY_SUPPRESSION: TopicKind.EMERGENCY_SUPPRESSION,
    EMERGENCY_EVACUATION: TopicKind.EMERGENCY_EVACUATION,
}


def _parse_command(kind: TopicKind, p: list[str]) -> TopicInfo | None:
    # cmd/block/<b>/machine/<m>/<action> | cmd/block/<b>/hvac/mode | cmd/block/<b>/utilities/cutoff
    # act/block/<b>/machine/<m>/discharge
    if len(p) == 6 and p[1] == "block" and p[3] == "machine":
        return TopicInfo(kind, block=p[2], machine=p[4], subject="machine", action=p[5])
    if (
        kind == TopicKind.CMD
        and len(p) == 5
        and p[1] == "block"
        and (p[3], p[4])
        in {
            ("hvac", "mode"),
            ("utilities", "cutoff"),
        }
    ):
        return TopicInfo(kind, block=p[2], subject=p[3], action=p[4])
    return None


def parse(topic: str) -> TopicInfo:
    """Parse any topic of the catalog; raises `ValueError` for unknown topics."""
    if topic in _FIXED:
        return TopicInfo(_FIXED[topic])
    p = topic.split("/")
    info: TopicInfo | None = None
    match p:
        case ["raw", "block", b, "node", node]:
            info = TopicInfo(TopicKind.RAW_NODE, block=b, node=node)
        case ["raw", "block", b, "workers"]:
            info = TopicInfo(TopicKind.RAW_WORKERS, block=b)
        case ["health", node, aspect] if aspect in HEALTH_ASPECTS:
            info = TopicInfo(TopicKind.HEALTH, node=node, aspect=aspect)
        case ["block", b, "machine", mach, "status"]:
            info = TopicInfo(TopicKind.MACHINE_STATUS, block=b, machine=mach)
        case ["block", b, "machine", mach, domain] if domain in MACHINE_DOMAINS:
            info = TopicInfo(TopicKind.MACHINE_READING, block=b, machine=mach, aspect=domain)
        case ["block", b, "zone", "gases"]:
            info = TopicInfo(TopicKind.ZONE_GASES, block=b)
        case ["block", b, "airflow"]:
            info = TopicInfo(TopicKind.AIRFLOW, block=b)
        case ["block", b, "workers"]:
            info = TopicInfo(TopicKind.WORKERS, block=b)
        case ["block", b, "status"]:
            info = TopicInfo(TopicKind.BLOCK_STATUS, block=b)
        case ["factory", "brief", incident]:
            info = TopicInfo(TopicKind.BRIEF, incident_id=incident)
        case ["cmd", *_]:
            info = _parse_command(TopicKind.CMD, p)
        case ["act", *_]:
            info = _parse_command(TopicKind.ACT, p)
        case ["ack", *rest] if rest:
            original = parse("/".join(rest))
            if original.kind in (TopicKind.CMD, TopicKind.ACT):
                info = TopicInfo(
                    TopicKind.ACK,
                    block=original.block,
                    machine=original.machine,
                    subject=original.subject,
                    action=original.action,
                    original=original,
                )
        case ["trace", agent_id]:
            info = TopicInfo(TopicKind.TRACE, agent_id=agent_id)
    if info is None:
        raise ValueError(f"unknown topic: {topic!r}")
    return info


# decoding

TOPIC_MODELS: list[tuple[str, Any]] = [
    (SIM_CLOCK, m.SimClockMessage),
    (SIM_CONTROL, m.SimControl),
    (SIM_TRUTH, m.SimTruth),
    (SIM_READY, m.SimReady),
    (OPERATOR_VETO, m.OperatorVeto),
    (OPERATOR_RESET, m.OperatorReset),
    ("raw/block/+/node/+", m.RawSample),
    ("raw/block/+/workers", m.RawWorkers),
    (HEALTH_HEARTBEAT_ALL, m.Heartbeat),
    (HEALTH_LINK_ALL, m.LinkQuality),
    (HEALTH_VERDICT_ALL, m.Verdict),
    ("block/+/machine/+/temperature", m.TemperatureReading),
    ("block/+/machine/+/energy", m.EnergyReading),
    ("block/+/machine/+/gases", m.GasReading),
    (MACHINE_STATUS_ALL, m.MachineStatus),
    ("block/+/zone/gases", m.ZoneGasReading),
    ("block/+/airflow", m.AirflowReading),
    (WORKERS_ALL, m.WorkersStatus),
    (BLOCK_STATUS_ALL, m.ZoneStatus),
    (FACTORY_STATUS, m.FactoryStatus),
    (FACTORY_EMERGENCY, m.FactoryEmergency),
    (FACTORY_OPERATOR_REQUEST, m.OperatorRequest),
    (FACTORY_BRIEF_ALL, m.Brief),
    (CMD_ALL, m.Command),
    (ACT_ALL, m.Command),
    (ACK_ALL, m.Ack),
    (EMERGENCY_SUPPRESSION, m.SuppressionReport),
    (EMERGENCY_EVACUATION, m.EvacuationReport),
    (TRACE_ALL, m.DecisionTrace),
]

_ADAPTERS: list[tuple[str, TypeAdapter[Any]]] = [(pattern, TypeAdapter(tp)) for pattern, tp in TOPIC_MODELS]


def decode(topic: str, payload: bytes | str | dict[str, Any]) -> BaseModel:
    """Validate a payload with the model registered for the topic; raises `ValueError` for unknown topics."""
    data = json.loads(payload) if isinstance(payload, bytes | str) else payload
    for pattern, adapter in _ADAPTERS:
        if matches(pattern, topic):
            return adapter.validate_python(data)
    raise ValueError(f"no payload model for topic: {topic!r}")
