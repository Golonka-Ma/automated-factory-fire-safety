import json
from pathlib import Path
from typing import Any

import pytest

from firesafety.bench.expected import check, must_status, occurrences, passed, read_log
from firesafety.bench.runner import meta_path, parse_seeds
from firesafety.common import topics
from firesafety.sim.scenario import ExpectedItem, Scenario

RUN = "R1"


def _p(t: float, run_id: str = RUN, **fields: Any) -> dict[str, Any]:
    return {"sim_time": t, "run_id": run_id, **fields}


LOG: list[tuple[str, dict[str, Any]]] = [
    (topics.block_status("B1"), _p(1, system_state="OBSERVATION")),
    (topics.machine_status("B1", "SZ-07"), _p(60, risk_level="NOTICE")),
    (topics.machine_status("B1", "SZ-07"), _p(90, risk_level="WARNING")),
    (topics.block_status("B1"), _p(90, system_state="PREVENTION")),
    (topics.cmd_machine("B1", "SZ-07", "derate"), _p(90)),
    (topics.block_status("B1"), _p(91, system_state="PREVENTION")),
    (topics.machine_status("B1", "SZ-07"), _p(135, risk_level="CRITICAL")),
    (topics.cmd_machine("B1", "SZ-07", "isolate"), _p(135)),
    (topics.cmd_hvac_mode("B1"), _p(136)),
    (topics.machine_status("B1", "SZ-07"), _p(170, risk_level="NOTICE")),
    (topics.machine_status("B1", "SZ-07"), _p(200, risk_level="WARNING")),
    (topics.health_verdict("B1.M1.T1"), _p(10, verdict="TRUSTED")),
    (topics.health_verdict("B1.M1.T1"), _p(240, verdict="DEGRADED")),
    (topics.FACTORY_EMERGENCY, _p(210, evacuation_mode="none")),
    (topics.FACTORY_EMERGENCY, _p(212, evacuation_mode="partial")),
    (topics.FACTORY_OPERATOR_REQUEST, _p(274, request_id="A4-1", state="pending")),
    (topics.FACTORY_OPERATOR_REQUEST, _p(280, request_id="A4-1", state="pending")),
    (topics.factory_brief("INC-B2-1"), _p(305)),
    (topics.block_status("B1"), _p(290, system_state="OBSERVATION")),
    (topics.cmd_machine("B1", "M3", "derate"), _p(50, run_id="OTHER")),
]


def _item(**fields: Any) -> ExpectedItem:
    return ExpectedItem.model_validate(fields)


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"type": "zone_state", "block": "B1", "value": "PREVENTION"}, [90]),
        ({"type": "zone_state", "value": "OBSERVATION"}, [290]),  # the initial value is not an edge
        ({"type": "machine_level", "target": "B1.SZ-07", "at_least": "WARNING"}, [90, 200]),
        ({"type": "machine_level", "target": "B1.SZ-07", "at_least": "CRITICAL"}, [135]),
        ({"type": "command", "action": "derate", "target": "B1.SZ-07"}, [90]),
        ({"type": "command", "target": "B1"}, [90, 135, 136]),
        ({"type": "command", "action": "mode"}, [136]),
        ({"type": "verdict", "node": "B1.M1.T1", "value": "DEGRADED"}, [240]),
        ({"type": "verdict", "node": "B1.M1.T1", "value": "TRUSTED"}, []),
        ({"type": "evacuation_mode", "value": "partial"}, [212]),
        ({"type": "a4_request"}, [274]),
        ({"type": "brief"}, [305]),
    ],
)
def test_occurrences(fields: dict[str, Any], expected: list[float]) -> None:
    log = [(t, p) for t, p in LOG if p["run_id"] == RUN]
    assert occurrences(_item(**fields), log) == expected


def _scenario(must: list[dict[str, Any]], must_not: list[dict[str, Any]]) -> Scenario:
    return Scenario.model_validate(
        {"scenario_id": "T", "name": "t", "duration_s": 400, "expected": {"must": must, "must_not": must_not}}
    )


@pytest.mark.parametrize(
    ("first", "window", "status"),
    [
        (None, (10.0, 20.0), "MISSED"),
        (9.9, (10.0, 20.0), "EARLY"),
        (10.0, (10.0, 20.0), "OK"),
        (20.0, (10.0, 20.0), "OK"),
        (20.1, (10.0, 20.0), "LATE"),
        (5.0, None, "OK"),
    ],
)
def test_must_status(first: float | None, window: tuple[float, float] | None, status: str) -> None:
    assert must_status(first, window) == status


def test_check_statuses() -> None:
    scenario = _scenario(
        must=[
            {"type": "zone_state", "block": "B1", "value": "PREVENTION", "within": [85, 100]},
            {"type": "command", "action": "isolate", "within": [100, 120]},  # first occurrence too late
            {"type": "command", "action": "derate", "within": [95, 120]},  # first occurrence too early
            {"type": "command", "action": "suppress", "within": [100, 200]},  # never happens
        ],
        must_not=[
            {"type": "command", "target": "B1.M3"},  # only in another run
            {"type": "zone_state", "value": "ESCALATION"},
            {"type": "command", "action": "derate", "within": [0, 95]},
        ],
    )
    results = check(scenario, LOG, run_id=RUN)
    assert [(r.section, r.status, r.time) for r in results] == [
        ("must", "OK", 90),
        ("must", "LATE", 135),
        ("must", "EARLY", 90),
        ("must", "MISSED", None),
        ("must_not", "OK", None),
        ("must_not", "OK", None),
        ("must_not", "VIOLATED", 90),
    ]
    assert not passed(results)
    assert "LATE" in results[1].format()


def test_check_without_run_filter_sees_other_runs() -> None:
    scenario = _scenario(must=[], must_not=[{"type": "command", "target": "B1.M3"}])
    assert check(scenario, LOG)[0].status == "VIOLATED"
    assert passed(check(scenario, LOG, run_id=RUN))


def test_read_log_skips_malformed_lines(tmp_path: Path) -> None:
    path = tmp_path / "run.jsonl"
    lines = [
        json.dumps({"wall": "x", "topic": topics.SIM_CLOCK, "payload": {"sim_time": 1}}),
        "not json",
        json.dumps({"wall": "x"}),
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert read_log(path) == [(topics.SIM_CLOCK, {"sim_time": 1})]


def test_parse_seeds_and_meta_path() -> None:
    assert parse_seeds("3") == [3]
    assert parse_seeds("1-4") == [1, 2, 3, 4]
    assert parse_seeds("1, 5,7-8") == [1, 5, 7, 8]
    assert meta_path(Path("runs/S1-1-x.jsonl")) == Path("runs/S1-1-x.meta.json")
