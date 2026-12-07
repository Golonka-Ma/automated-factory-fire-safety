"""Enumerations shared by all services (docs/MQTT_CONTRACTS.md §4 and payload-specific values).

`RiskLevel` and `SystemState` are ordered by declaration. They are `StrEnum`s, so `<` would compare the
strings alphabetically: always use `rank`, `max_level` or `at_least` to compare them.
"""

from enum import StrEnum


class RiskLevel(StrEnum):
    NORMAL = "NORMAL"
    NOTICE = "NOTICE"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class SystemState(StrEnum):
    OBSERVATION = "OBSERVATION"
    PREVENTION = "PREVENTION"
    ESCALATION = "ESCALATION"


class HealthVerdict(StrEnum):
    TRUSTED = "TRUSTED"
    DEGRADED = "DEGRADED"
    QUARANTINED = "QUARANTINED"
    DEAD = "DEAD"


class FireClass(StrEnum):
    A = "A"
    B = "B"
    C = "C"
    D = "D"
    F = "F"
    ELECTRICAL = "ELECTRICAL"
    LI_ION = "LI_ION"


class IsolationState(StrEnum):
    ENERGIZED = "ENERGIZED"
    DERATED = "DERATED"
    ISOLATED = "ISOLATED"


class SuppressionState(StrEnum):
    READY = "READY"
    DISCHARGED = "DISCHARGED"
    FAULT = "FAULT"


class UtilityState(StrEnum):
    ACTIVE = "ACTIVE"
    CUTOFF = "CUTOFF"


class EvacuationMode(StrEnum):
    NONE = "none"
    PARTIAL = "partial"
    FULL = "full"


class AuthorityLevel(StrEnum):
    A1 = "A1"
    A2 = "A2"
    A3 = "A3"
    A4 = "A4"


class AckResult(StrEnum):
    DONE = "DONE"
    REJECTED = "REJECTED"
    FAILED = "FAILED"


class DutyState(StrEnum):
    OFF = "off"
    IDLE = "idle"
    RUNNING = "running"
    OVERLOAD = "overload"


class HvacMode(StrEnum):
    NORMAL = "normal"
    CONTAINMENT = "containment"


# values used in specific payloads


class ClockState(StrEnum):
    IDLE = "idle"
    RUNNING = "running"
    FINISHED = "finished"


class SimAction(StrEnum):
    LOAD = "load"
    START = "start"
    STOP = "stop"
    SET_SPEED = "set_speed"
    INJECT_FAULT = "inject_fault"


class ReadyComponent(StrEnum):
    RUNTIME = "runtime"
    RECORDER = "recorder"


class RequestState(StrEnum):
    PENDING = "pending"
    VETOED = "vetoed"
    EXECUTED = "executed"


class NodeKind(StrEnum):
    TEMPERATURE = "temperature"
    GAS = "gas"
    ENERGY = "energy"
    ZONE_GAS = "zone_gas"
    AIRFLOW = "airflow"


class MachineClass(StrEnum):
    CABINET = "cabinet"
    MOTOR = "motor"
    BATTERY_RACK = "battery_rack"


class SuppressionAgentKind(StrEnum):
    N2 = "N2"
    WATER_MIST = "WATER_MIST"


class SuppressionAuthority(StrEnum):
    ZONE = "zone"
    FACTORY = "factory"


class DecisionEngine(StrEnum):
    DETERMINISTIC = "deterministic"
    LANGGRAPH = "langgraph"


class FaultType(StrEnum):
    DRIFT = "drift"
    SPIKES = "spikes"
    STUCK = "stuck"
    DEAD = "dead"
    LINK = "link"


# ordering helpers

type OrderedLevel = RiskLevel | SystemState


def rank(level: OrderedLevel) -> int:
    """Position of the level in its enum's declaration order (0 = lowest)."""
    return list(type(level)).index(level)


def max_level[T: (RiskLevel, SystemState)](*levels: T) -> T:
    """Highest of the given levels (all of the same enum)."""
    if not levels:
        raise ValueError("max_level() needs at least one level")
    return max(levels, key=rank)


def at_least(level: OrderedLevel, minimum: OrderedLevel) -> bool:
    """True when `level` is the same as or higher than `minimum` (same enum)."""
    if type(level) is not type(minimum):
        raise TypeError(f"cannot compare {type(level).__name__} with {type(minimum).__name__}")
    return rank(level) >= rank(minimum)
