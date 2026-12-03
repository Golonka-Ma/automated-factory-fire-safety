"""Simulator, recorder and bench against a real broker (`docker compose up -d mosquitto`).


Skipped when the broker is not reachable.
"""

import asyncio
import socket
from collections import Counter
from pathlib import Path

import pytest

from firesafety.bench.expected import read_log
from firesafety.bench.runner import run_one
from firesafety.common import topics
from firesafety.common.config import Settings, load_config
from firesafety.common.enums import AuthorityLevel
from firesafety.common.envelope import make
from firesafety.common.messages import Command
from firesafety.common.mqtt import MqttBus, Payload, run_async
from firesafety.sim.engine import Simulator

pytestmark = pytest.mark.integration


ROOT = Path(__file__).resolve().parents[2]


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


def test_bench_run_s1_without_agents(settings: Settings, tmp_path: Path) -> None:
    result = run_one("S1", 1, "deterministic", 20.0, agents=False, settings=settings.model_copy(
        update={"runs_dir": tmp_path}))  # fmt: skip
    assert result.sim_exit_code == 0, (tmp_path / f"{result.run_id}.simulator.log").read_text("utf-8")
    log = read_log(result.log_path)
    assert log, "the recorder wrote nothing"

    per_second = 2 * 360  # 2 Hz for 360 s
    raw_counts = Counter(t for t, _ in log if t.startswith("raw/block/") and t.endswith(".T1"))
    for topic, count in raw_counts.items():
        assert abs(count - per_second) <= 0.05 * per_second, f"{topic}: {count} samples"
    clocks = [p for t, p in log if t == topics.SIM_CLOCK]
    assert abs(len(clocks) - 361) <= 0.05 * 361
    assert clocks[-1]["state"] == "finished"

    # No agents ran, so every `must` item of S1 is missed.
    must = [r for r in result.results if r.section == "must"]
    assert must and all(r.status == "MISSED" for r in must)


def test_manual_derate_command_is_applied(settings: Settings) -> None:
    config = load_config(settings.config_dir)

    async def scenario() -> tuple[str, list[float], list[float]]:
        currents: list[tuple[float, float]] = []
        acks: list[str] = []
        async with MqttBus(settings.mqtt_host, settings.mqtt_port, "it-sim") as bus:
            sim = Simulator(bus, config, settings.scenarios_dir, speed=10.0)
            await sim.setup()

            async def on_energy(topic: str, payload: Payload) -> None:
                currents.append((payload["sim_time"], sum(payload["i"])))

            async def on_ack(topic: str, payload: Payload) -> None:
                acks.append(payload["result"])

            await bus.subscribe(topics.raw_node("B1", "B1.SZ-07.E1"), on_energy)
            await bus.subscribe(topics.ack_for(topics.cmd_machine("B1", "SZ-07", "derate")), on_ack)
            run_id = sim.load("S1", seed=1, run_id="it-derate")
            await sim.start()
            runner = asyncio.create_task(sim.run_scenario())
            while sim.run is not None and sim.run.now < 5.0:
                await asyncio.sleep(0.05)
            command = make(
                Command,
                src="it-test",
                sim_time=sim.run.now if sim.run else 0.0,
                run_id=run_id,
                authority_level=AuthorityLevel.A2,
                params={"percent": 70},
                reason="integration test",
            )
            await bus.publish(topics.cmd_machine("B1", "SZ-07", "derate"), command)
            while sim.run is not None and sim.run.now < 12.0:
                await asyncio.sleep(0.05)
            await sim.finish()
            await runner
        before = [c for t, c in currents if t < 5.0]
        after = [c for t, c in currents if t >= 8.0]
        return (acks[0] if acks else "none"), before, after

    ack, before, after = run_async(scenario())
    assert ack == "DONE"
    ratio = (sum(after) / len(after)) / (sum(before) / len(before))
    assert ratio == pytest.approx(0.7, abs=0.05)
