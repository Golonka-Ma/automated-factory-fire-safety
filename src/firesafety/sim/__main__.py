"""`python -m firesafety.sim` — the simulator service (PLAN §6).

Service mode (default): idle clock, waits for `sim/control` (`load`, `start`, ...).
Autostart mode (`--autostart`, used by the bench): loads `--scenario`, waits for `sim/ready` from the
components in `--wait-for`, runs the scenario once and exits.
"""

import argparse
import asyncio
import logging
import sys

from firesafety.common.config import Settings, load_config
from firesafety.common.mqtt import MqttBus, run_async
from firesafety.sim.engine import Simulator

log = logging.getLogger("firesafety.sim")

EXIT_NOT_READY = 2
FLUSH_DELAY_S = 1.0


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m firesafety.sim", description=__doc__)
    parser.add_argument("--scenario", help="scenario id, e.g. S1 (required with --autostart)")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--speed", type=float, help="simulation speed (default: SIM_SPEED)")
    parser.add_argument("--run-id", help="run id to use (default: generated)")
    parser.add_argument("--autostart", action="store_true", help="run --scenario once and exit")
    parser.add_argument("--wait-for", default="", help="comma-separated components, e.g. recorder,runtime")
    parser.add_argument("--ready-timeout", type=float, default=30.0, help="seconds to wait for --wait-for")
    args = parser.parse_args(argv)
    if args.autostart and not args.scenario:
        parser.error("--autostart needs --scenario")
    return args


async def _main(args: argparse.Namespace) -> int:
    settings = Settings.from_env()
    config = load_config(settings.config_dir)
    speed = args.speed if args.speed is not None else settings.sim_speed
    async with MqttBus(settings.mqtt_host, settings.mqtt_port, "simulator") as bus:
        simulator = Simulator(bus, config, settings.scenarios_dir, speed)
        await simulator.setup()
        if not args.autostart:
            log.info("simulator ready (service mode), speed %.2f", speed)
            await simulator.serve()
            return 0
        run_id = simulator.load(args.scenario, args.seed, args.run_id)
        components = {c.strip() for c in args.wait_for.split(",") if c.strip()}
        if components:
            try:
                await simulator.wait_ready(components, args.ready_timeout)
            except TimeoutError as exc:
                log.error("%s", exc)
                return EXIT_NOT_READY
        log.info("starting run %s at speed %.2f", run_id, speed)
        await simulator.start()
        await simulator.run_scenario()
        await asyncio.sleep(FLUSH_DELAY_S)  # let the last QoS 0 messages leave before disconnecting
        return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return run_async(_main(_parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
