"""Identifier formats (docs/MQTT_CONTRACTS.md §1)."""

from datetime import UTC, datetime

ZONE = "zone"

# Fixed agent and publisher ids
DIAGNOSTIC = "diagnostic"
FACTORY = "factory"
SUPPRESSION = "suppression"
EVACUATION = "evacuation"
FIRE_SUPPORT = "fire_support"
SIMULATOR = "simulator"
RECORDER = "recorder"
BENCH = "bench"
DASHBOARD = "dashboard"
OPERATOR = "operator"


def run_id(scenario_id: str, seed: int, engine: str | None = None, when: datetime | None = None) -> str:
    """`<scenario>-<seed>-<engine>-<yyyymmddThhmmss>` (bench) or `<scenario>-<seed>-<yyyymmddThhmmss>`."""
    stamp = (when or datetime.now(UTC)).strftime("%Y%m%dT%H%M%S")
    parts = [scenario_id, str(seed)] + ([engine] if engine else []) + [stamp]
    return "-".join(parts)


def incident_id(block: str, n: int) -> str:
    return f"INC-{block}-{n}"


def worker_id(block: str, n: int) -> str:
    return f"W-{block}-{n}"


def node_id(block: str, owner: str, sensor: str) -> str:
    """`<block>.<machine>.<sensor>` or `<block>.zone.<sensor>`."""
    return f"{block}.{owner}.{sensor}"


def parse_node_id(node: str) -> tuple[str, str, str]:
    """Split a node id into (block, owner, sensor)."""
    parts = node.split(".")
    if len(parts) != 3 or not all(parts):
        raise ValueError(f"invalid node id: {node!r}")
    return parts[0], parts[1], parts[2]


def machine_ref(block: str, machine: str) -> str:
    """`<block>.<machine>`, used wherever a payload names a machine outside its own topic."""
    return f"{block}.{machine}"


def parse_machine_ref(ref: str) -> tuple[str, str]:
    block, sep, machine = ref.partition(".")
    if not sep or not block or not machine or "." in machine:
        raise ValueError(f"invalid machine reference: {ref!r}")
    return block, machine


def reader_agent_id(domain: str, block: str, owner: str) -> str:
    return f"reader.{domain}.{block}.{owner}"


def machine_agent_id(block: str, machine: str) -> str:
    return f"machine.{block}.{machine}"


def zone_agent_id(block: str) -> str:
    return f"zone.{block}"
