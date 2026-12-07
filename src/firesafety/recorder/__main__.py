"""`python -m firesafety.recorder` — writes every MQTT message to `RUNS_DIR/<run_id>.jsonl` (PLAN §2.1).

One JSON line per message: `{"wall": "<ISO>", "topic": "...", "payload": {...}}`.
With `--run-id` everything goes to that run's file and the recorder exits 5 s after the run finished.
Without it the file follows the `run_id` of `sim/clock` (nothing is written while the simulator is idle).
"""

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import TextIO

from firesafety.common import topics
from firesafety.common.clock import SimClock
from firesafety.common.config import Settings
from firesafety.common.enums import ReadyComponent
from firesafety.common.envelope import utc_now_iso
from firesafety.common.lifecycle import RunLifecycle
from firesafety.common.mqtt import MqttBus, Payload, run_async

log = logging.getLogger("firesafety.recorder")


class RunRecorder:
    def __init__(self, runs_dir: Path, fixed_run_id: str | None) -> None:
        self._runs_dir = runs_dir
        self._fixed_run_id = fixed_run_id
        self._clock_run_id = ""
        self._file: TextIO | None = None
        self._file_run_id: str | None = None

    def _target_run(self, topic: str, payload: Payload) -> str:
        if self._fixed_run_id is not None:
            return self._fixed_run_id
        if topic == topics.SIM_CLOCK:
            self._clock_run_id = str(payload.get("run_id") or "")
        return self._clock_run_id

    async def on_message(self, topic: str, payload: Payload) -> None:
        run_id = self._target_run(topic, payload)
        if not run_id:
            return
        if self._file_run_id != run_id:
            self.close()
            self._runs_dir.mkdir(parents=True, exist_ok=True)
            path = self._runs_dir / f"{run_id}.jsonl"
            self._file = path.open("a", encoding="utf-8", buffering=1)
            self._file_run_id = run_id
            log.info("recording run %s to %s", run_id, path)
        assert self._file is not None
        line = {"wall": utc_now_iso(), "topic": topic, "payload": payload}
        self._file.write(json.dumps(line, ensure_ascii=False) + "\n")

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None
            self._file_run_id = None


async def _main(run_id: str | None) -> int:
    settings = Settings.from_env()
    async with MqttBus(settings.mqtt_host, settings.mqtt_port, "recorder") as bus:
        clock = SimClock()
        await clock.attach(bus)
        recorder = RunRecorder(settings.runs_dir, run_id)
        await bus.subscribe(topics.ALL, recorder.on_message)
        lifecycle = RunLifecycle(bus, clock, ReadyComponent.RECORDER, run_id)
        try:
            await lifecycle.run_until_done()
        finally:
            recorder.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m firesafety.recorder", description=__doc__)
    parser.add_argument("--run-id", help="record only this run and exit after it finished")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return run_async(_main(args.run_id))


if __name__ == "__main__":
    sys.exit(main())
