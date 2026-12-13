"""Compact input to the zone decider, taken entirely from the recorded context."""

import yaml

from firesafety.agents.decision.contracts import ZoneContext


class _ContextDumper(yaml.SafeDumper):
    pass


_ContextDumper.add_representer(type(None), lambda dumper, _: dumper.represent_str("n/a"))

_SENSOR_UNITS = {"co": "co_ppm", "h2": "h2_ppm", "smoke": "smoke_pct_per_m"}


def render_zone_context(ctx: ZoneContext) -> str:
    data = ctx.model_dump(mode="json")
    for section in ("zone_sensors", "zone_indicators"):
        data[section] = {_SENSOR_UNITS.get(key, key): value for key, value in data[section].items()}
    # Keep fractional values around thresholds and deadlines distinguishable.
    return yaml.dump(data, Dumper=_ContextDumper, sort_keys=False, allow_unicode=True, width=120)
