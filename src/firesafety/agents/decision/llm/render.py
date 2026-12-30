"""Compact input to the LangGraph deciders, taken entirely from the decision context (PLAN §7.4).

YAML keeps every field of the context. `null` is written as `n/a`, numbers keep their full precision (a value
of 50.04 must stay distinguishable from a 50 ppm threshold) and measured values carry their unit in the name.
"""

import yaml
from pydantic import BaseModel

from firesafety.agents.decision.contracts import (
    FactoryContext,
    FireSupportContext,
    MachineContext,
    ZoneContext,
)


class _ContextDumper(yaml.SafeDumper):
    pass


_ContextDumper.add_representer(type(None), lambda dumper, _: dumper.represent_str("n/a"))


_SENSOR_UNITS = {"co": "co_ppm", "h2": "h2_ppm", "smoke": "smoke_pct_per_m"}
_FEATURE_UNITS = {
    "t_max": "t_max_c",
    "t_max_confirmed": "t_max_confirmed_c",
    "dT_dt_max": "dT_dt_max_c_per_min",
    "dT_dt_confirmed": "dT_dt_confirmed_c_per_min",
    "co": "co_ppm",
    "o3": "o3_ppb",
    "h2": "h2_ppm",
    "smoke": "smoke_pct_per_m",
    "i_leak": "i_leak_ma",
    "phase_asymmetry": "phase_asymmetry_pct",
}


def _dump(data: dict) -> str:
    return yaml.dump(data, Dumper=_ContextDumper, sort_keys=False, allow_unicode=True, width=120)


def render_zone_context(ctx: ZoneContext) -> str:
    data = ctx.model_dump(mode="json")
    for section in ("zone_sensors", "zone_indicators"):
        data[section] = {_SENSOR_UNITS.get(key, key): value for key, value in data[section].items()}
    return _dump(data)


def render_machine_context(ctx: MachineContext) -> str:
    data = ctx.model_dump(mode="json")
    data["features"] = {_FEATURE_UNITS.get(key, key): value for key, value in data["features"].items()}
    return _dump(data)


def render_factory_context(ctx: FactoryContext) -> str:
    return _dump(ctx.model_dump(mode="json"))


def render_fire_support_context(ctx: FireSupportContext) -> str:
    return _dump(ctx.model_dump(mode="json"))


def render_json(ctx: BaseModel) -> str:
    """Exact JSON of the context; used only by the test-only `oracle` provider (D36)."""
    return ctx.model_dump_json()
