"""Challenge scenarios S5-S7 with the deterministic engine (`docker compose up -d mosquitto`).

The challenge suite is built on the weak points of the Stage 1 rules, so these tests check that each trap
works as documented in PLAN §6.4, not that Stage 1 passes. Skipped when the broker is not reachable.
"""

import socket
from pathlib import Path

import pytest

from firesafety.bench.expected import ItemResult, occurrences, read_log
from firesafety.bench.runner import RunResult, run_one
from firesafety.common.config import Settings
from firesafety.sim.scenario import ExpectedItem

pytestmark = pytest.mark.integration


ROOT = Path(__file__).resolve().parents[2]
SPEED = 20.0
ARC_AT = 460.0  # S5: insulation breakdown and arc


@pytest.fixture(scope="module")
def settings() -> Settings:
    settings = Settings.from_env().model_copy(
        update={"config_dir": ROOT / "config", "scenarios_dir": ROOT / "scenarios"}
    )
    try:
        socket.create_connection((settings.mqtt_host, settings.mqtt_port), timeout=1.0).close()
    except OSError:
        pytest.skip(f"MQTT broker not reachable at {settings.mqtt_host}:{settings.mqtt_port}")
    return settings


def _run(settings: Settings, tmp_path: Path, scenario_id: str) -> RunResult:
    run_settings = settings.model_copy(update={"runs_dir": tmp_path})
    result = run_one(scenario_id, 1, "deterministic", SPEED, agents=True, settings=run_settings)
    assert result.sim_exit_code == 0, (tmp_path / f"{result.run_id}.simulator.log").read_text("utf-8")
    rejections = [
        payload["guard_rejections"]
        for topic, payload in read_log(result.log_path)
        if topic.startswith("trace/") and payload["guard_rejections"]
    ]
    assert not rejections, f"guard rejections in {result.run_id}: {rejections[:5]}"
    return result


def _report(result: RunResult) -> str:
    return "\n".join(r.format() for r in result.results)


def _statuses(result: RunResult) -> list[tuple[str, str]]:
    return [(r.section, r.status) for r in result.results]


def _item(result: RunResult, section: str, type_: str, action: str | None = None) -> ItemResult:
    return next(
        r
        for r in result.results
        if r.section == section and r.item.type == type_ and (action is None or r.item.action == action)
    )


def test_s5_stage_1_reacts_only_at_the_arc(settings: Settings, tmp_path: Path) -> None:
    """Unless the amplitude jitter pushes two groups over WARNING by chance."""
    result = _run(settings, tmp_path, "S5")
    notice = ExpectedItem(type="machine_level", target="B1.SZ-07", at_least="NOTICE")
    first_notice = occurrences(notice, read_log(result.log_path))
    assert first_notice and first_notice[0] < 300, _report(result)  # the weak signals are seen
    derate = _item(result, "must", "command", "derate")
    isolate = _item(result, "must_not", "command", "isolate")
    suppress = _item(result, "must_not", "command", "suppress")
    if derate.time is None or derate.time >= ARC_AT:
        # The usual Stage 1 outcome: NOTICE only, then the arc, isolation and suppression.
        assert isolate.status == "VIOLATED" and (isolate.time or 0.0) >= ARC_AT, _report(result)
        assert suppress.status == "VIOLATED", _report(result)
    elif derate.time < ARC_AT - 2.0:  # the derate takes effect after the PLC delay
        # The amplitude jitter pushed two groups over WARNING: the derate prevented the arc.
        assert (isolate.status, suppress.status) == ("OK", "OK"), _report(result)


def test_s6_stage_1_contains_but_never_escalates(settings: Settings, tmp_path: Path) -> None:
    result = _run(settings, tmp_path, "S6")
    assert _statuses(result) == [
        ("must", "OK"),  # PREVENTION from the zone sensors
        ("must", "MISSED"),  # ESCALATION needs a CRITICAL machine or a man-down
        ("must", "MISSED"),  # so nobody is evacuated
        ("must_not", "OK"),
        ("must_not", "OK"),
    ], _report(result)


def test_s7_stage_1_trusts_the_drifting_sensor(settings: Settings, tmp_path: Path) -> None:
    result = _run(settings, tmp_path, "S7")
    assert _statuses(result) == [
        ("must", "OK"),  # NOTICE from the drifting smoke reading
        ("must_not", "VIOLATED"),  # false WARNING once CO and smoke both cross WARNING
        ("must_not", "VIOLATED"),  # latched derate of M1
        ("must_not", "VIOLATED"),  # zone PREVENTION
    ], _report(result)
