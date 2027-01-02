"""Evaluation of a scenario's `expected` items against a run log (docs/CONFIG_REFERENCE.md §5.3).

Items are edge-based: an occurrence is the moment a condition becomes true. Initial values (zone
`OBSERVATION`, machine `NORMAL`, verdict `TRUSTED`, evacuation `none`) are implicit, so the first message
counts as an occurrence only if it differs from them. A `must` item is OK when its first occurrence lies in
its window, EARLY or LATE when it lies before or after the window, and MISSED when there is none.
"""

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from firesafety.common import topics
from firesafety.common.enums import RiskLevel, at_least
from firesafety.common.topics import TopicKind
from firesafety.sim.scenario import ExpectedItem, Scenario

LogEntry = tuple[str, dict[str, Any]]
Status = Literal["OK", "EARLY", "LATE", "MISSED", "VIOLATED"]


@dataclass(frozen=True)
class ItemResult:
    section: Literal["must", "must_not"]
    item: ExpectedItem
    status: Status
    time: float | None  # first relevant occurrence (None if there was none)

    def format(self) -> str:
        at = f" at t={self.time:.1f}" if self.time is not None else ""
        return f"{self.status:<8} {self.section:<8} {self.item.describe()}{at}"


def read_log(path: str | Path) -> list[LogEntry]:
    """Read a recorder JSONL file; malformed lines are skipped."""
    entries: list[LogEntry] = []
    with Path(path).open(encoding="utf-8") as fh:
        for line in fh:
            try:
                record = json.loads(line)
                entries.append((record["topic"], record["payload"]))
            except (ValueError, KeyError, TypeError):
                continue
    return entries


def meta_path(log_path: Path) -> Path:
    """`RUNS_DIR/<run_id>.meta.json` next to `RUNS_DIR/<run_id>.jsonl`."""
    return log_path.with_name(log_path.name.removesuffix(".jsonl") + ".meta.json")


def _parse(topic: str) -> topics.TopicInfo | None:
    try:
        return topics.parse(topic)
    except ValueError:
        return None


def command_matches(item: ExpectedItem, info: topics.TopicInfo) -> bool:
    """True when a `cmd/` topic has the action and target of a `command` item (the window is not checked)."""
    if item.action is not None and info.action != item.action:
        return False
    if item.target is not None:
        block, _, machine = item.target.partition(".")
        if info.block != block or (machine and info.machine != machine):
            return False
    return True


def _edges(
    log: list[LogEntry],
    kind: TopicKind,
    key_of: Callable[[topics.TopicInfo], str | None],
    value_of: Callable[[dict[str, Any]], Any],
    initial: Any,
) -> Iterator[tuple[str, Any, float]]:
    """Yield (key, new value, sim_time) each time the tracked value of a key changes."""
    last: dict[str, Any] = {}
    for topic, payload in log:
        info = _parse(topic)
        if info is None or info.kind != kind:
            continue
        key = key_of(info)
        if key is None:
            continue
        value = value_of(payload)
        if value is None:
            continue
        if value != last.get(key, initial):
            last[key] = value
            yield key, value, float(payload.get("sim_time", 0.0))


def occurrences(item: ExpectedItem, log: list[LogEntry]) -> list[float]:
    """Simulation times at which the item occurs, in log order."""
    times: list[float] = []
    if item.type == "zone_state":
        for block, value, t in _edges(
            log, TopicKind.BLOCK_STATUS, lambda i: i.block, lambda p: p.get("system_state"), "OBSERVATION"
        ):
            if value == item.value and (item.block is None or block == item.block):
                times.append(t)
    elif item.type == "machine_level":
        assert item.at_least is not None and item.target is not None
        previous: dict[str, RiskLevel] = {}
        for topic, payload in log:
            info = _parse(topic)
            if info is None or info.kind != TopicKind.MACHINE_STATUS:
                continue
            target = f"{info.block}.{info.machine}"
            if target != item.target:
                continue
            try:
                level = RiskLevel(payload.get("risk_level"))
            except ValueError:
                continue
            before = previous.get(target, RiskLevel.NORMAL)
            previous[target] = level
            if at_least(level, item.at_least) and not at_least(before, item.at_least):
                times.append(float(payload.get("sim_time", 0.0)))
    elif item.type == "command":
        for topic, payload in log:
            info = _parse(topic)
            if info is not None and info.kind == TopicKind.CMD and command_matches(item, info):
                times.append(float(payload.get("sim_time", 0.0)))
    elif item.type == "verdict":

        def verdict_node(info: topics.TopicInfo) -> str | None:
            return info.node if info.aspect == "verdict" else None

        verdict_edges = _edges(log, TopicKind.HEALTH, verdict_node, lambda p: p.get("verdict"), "TRUSTED")
        for node, value, t in verdict_edges:
            if node == item.node and value == item.value:
                times.append(t)
    elif item.type == "evacuation_mode":
        for _, value, t in _edges(
            log, TopicKind.FACTORY_EMERGENCY, lambda i: "factory", lambda p: p.get("evacuation_mode"), "none"
        ):
            if value == item.value:
                times.append(t)
    elif item.type == "a4_request":
        seen: set[str] = set()
        for topic, payload in log:
            info = _parse(topic)
            if info is None or info.kind != TopicKind.OPERATOR_REQUEST or payload.get("state") != "pending":
                continue
            request_id = str(payload.get("request_id"))
            if request_id not in seen:
                seen.add(request_id)
                times.append(float(payload.get("sim_time", 0.0)))
    elif item.type == "brief":
        for topic, payload in log:
            info = _parse(topic)
            if info is not None and info.kind == TopicKind.BRIEF:
                times.append(float(payload.get("sim_time", 0.0)))
    return times


def _in_window(t: float, window: tuple[float, float] | None) -> bool:
    return window is None or window[0] <= t <= window[1]


def must_status(first: float | None, window: tuple[float, float] | None) -> Status:
    """Status of a `must` item from its first occurrence."""
    if first is None:
        return "MISSED"
    if window is not None and first < window[0]:
        return "EARLY"
    if window is not None and first > window[1]:
        return "LATE"
    return "OK"


def check(scenario: Scenario, log: list[LogEntry], run_id: str | None = None) -> list[ItemResult]:
    """Evaluate all expected items; with `run_id` only messages of that run are considered."""
    if run_id is not None:
        log = [(t, p) for t, p in log if p.get("run_id") == run_id]
    results: list[ItemResult] = []
    for item in scenario.expected.must:
        times = occurrences(item, log)
        first = times[0] if times else None
        results.append(ItemResult("must", item, must_status(first, item.within), first))
    for item in scenario.expected.must_not:
        hits = [t for t in occurrences(item, log) if _in_window(t, item.within)]
        results.append(ItemResult("must_not", item, "VIOLATED" if hits else "OK", hits[0] if hits else None))
    return results


def passed(results: list[ItemResult]) -> bool:
    return all(r.status == "OK" for r in results)
