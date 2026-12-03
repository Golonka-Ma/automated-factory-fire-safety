"""MqttBus against a real broker (`docker compose up -d mosquitto`).

Skipped when the broker is not reachable.
"""

import asyncio
import socket
import uuid

import pytest

from firesafety.common import topics
from firesafety.common.config import Settings
from firesafety.common.enums import ClockState
from firesafety.common.envelope import make
from firesafety.common.messages import OperatorReset, SimClockMessage
from firesafety.common.mqtt import MqttBus, Payload, run_async

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def settings() -> Settings:
    settings = Settings.from_env()
    try:
        socket.create_connection((settings.mqtt_host, settings.mqtt_port), timeout=1.0).close()
    except OSError:
        pytest.skip(f"MQTT broker not reachable at {settings.mqtt_host}:{settings.mqtt_port}")
    return settings


def test_publish_and_receive_qos0_and_qos1_with_wildcards(settings: Settings) -> None:
    run = f"it-{uuid.uuid4().hex[:8]}"  # filters out traffic of other runs on the same broker

    async def scenario() -> dict[str, list[str]]:
        received: dict[str, list[str]] = {"all": [], "reset": []}
        done = asyncio.Event()

        async def on_all(topic: str, payload: Payload) -> None:
            if payload.get("run_id") == run:
                received["all"].append(topic)
                if len(received["all"]) == 2:
                    done.set()

        async def on_reset(topic: str, payload: Payload) -> None:
            if payload.get("run_id") == run:
                received["reset"].append(topic)

        async with MqttBus(settings.mqtt_host, settings.mqtt_port, "it-test") as bus:
            await bus.subscribe(topics.ALL, on_all)
            await bus.subscribe(topics.OPERATOR_RESET, on_reset)
            # QoS 1 topic, then QoS 0 topic
            reset = make(OperatorReset, src="bench", sim_time=0, run_id=run, target="B1")
            await bus.publish(topics.OPERATOR_RESET, reset)
            clock = make(
                SimClockMessage,
                src="simulator",
                sim_time=1.0,
                run_id=run,
                state=ClockState.RUNNING,
                speed=1.0,
            )
            await bus.publish(topics.SIM_CLOCK, clock)
            await asyncio.wait_for(done.wait(), timeout=5.0)
            await asyncio.sleep(0.2)  # let the second handler finish
        return received

    received = run_async(scenario())
    assert sorted(received["all"]) == sorted([topics.OPERATOR_RESET, topics.SIM_CLOCK])
    assert received["reset"] == [topics.OPERATOR_RESET]
