"""Bench pre-flight check (`docker compose up -d mosquitto`; nothing else may be running).

Skipped when the broker is not reachable.
"""

import asyncio
import socket

import pytest

from firesafety.bench.runner import foreign_components
from firesafety.common import topics
from firesafety.common.config import Settings
from firesafety.common.enums import ReadyComponent
from firesafety.common.envelope import make
from firesafety.common.messages import SimReady
from firesafety.common.mqtt import MqttBus, run_async

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def settings() -> Settings:
    settings = Settings.from_env()
    try:
        socket.create_connection((settings.mqtt_host, settings.mqtt_port), timeout=1.0).close()
    except OSError:
        pytest.skip(f"MQTT broker not reachable at {settings.mqtt_host}:{settings.mqtt_port}")
    return settings


def test_broker_is_free(settings: Settings) -> None:
    found = run_async(foreign_components(settings, 2.0))
    assert found == [], "stop them first, e.g. `docker compose stop simulator runtime recorder`"


def test_a_foreign_runtime_is_detected(settings: Settings) -> None:
    async def scenario() -> list[str]:
        async with MqttBus(settings.mqtt_host, settings.mqtt_port, "foreign-runtime") as bus:

            async def announce() -> None:
                while True:
                    fields = {"sim_time": 0.0, "run_id": "", "component": ReadyComponent.RUNTIME}
                    await bus.publish(topics.SIM_READY, make(SimReady, src="runtime", **fields))
                    await asyncio.sleep(0.5)

            task = asyncio.create_task(announce())
            try:
                return await foreign_components(settings, 1.5)
            finally:
                task.cancel()

    assert run_async(scenario()) == ["runtime on sim/ready"]
