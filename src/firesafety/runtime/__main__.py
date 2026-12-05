"""`python -m firesafety.runtime` — all agents in one process (PLAN §2.1).

With `--run-id` (bench mode) the runtime announces `sim/ready` for that run and exits 5 s after it finished.
Without it (service mode) it keeps running and rebuilds its agents for every new run.
"""

import argparse
import logging
import sys

from firesafety.common.config import Settings, load_config
from firesafety.common.enums import ReadyComponent
from firesafety.common.lifecycle import RunLifecycle
from firesafety.common.mqtt import MqttBus, run_async
from firesafety.runtime.registry import Runtime

log = logging.getLogger("firesafety.runtime")


async def _main(run_id: str | None) -> int:
    settings = Settings.from_env()
    config = load_config(settings.config_dir)
    async with MqttBus(settings.mqtt_host, settings.mqtt_port, "runtime") as bus:
        runtime = Runtime(bus, config, settings)
        await runtime.start()
        log.info("runtime ready (decision engine: %s)", settings.decision_engine.value)
        await RunLifecycle(bus, runtime.clock, ReadyComponent.RUNTIME, run_id).run_until_done()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m firesafety.runtime", description=__doc__)
    parser.add_argument("--run-id", help="serve only this run and exit after it finished")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return run_async(_main(args.run_id))


if __name__ == "__main__":
    sys.exit(main())
