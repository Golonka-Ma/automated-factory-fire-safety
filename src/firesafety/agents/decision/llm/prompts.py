"""Load a packaged system prompt and hash the text actually sent to the model (PLAN §7.5).

Numbers are filled in from `config/rules.yaml` when the prompt is loaded, so they cannot diverge from Stage 1.
"""

from collections.abc import Callable
from hashlib import sha256
from importlib.resources import files
from typing import Any

from firesafety.agents.decision.deterministic.zone import MIN_CONFIRMATION_SOURCES
from firesafety.common.config import Rules, Thresholds


def _num(value: float | None) -> str:
    return "none" if value is None else f"{value:g}"


def _row(name: str, unit: str, t: Thresholds) -> str:
    return f"| {name} | {unit} | {_num(t.notice)} | {_num(t.warning)} |"


def _machine_thresholds(rules: Rules) -> str:
    ind = rules.machine_indicators
    rows = [
        "| Indicator | Unit | NOTICE | WARNING |",
        "|---|---|---|---|",
        *(_row(f"t_max ({cls.value})", "°C", r.t_max) for cls, r in rules.machine_classes.items()),
        _row("dT_dt", "°C/min", ind.dT_dt),
        _row("o3", "ppb", ind.o3),
        _row("co", "ppm", ind.co),
        _row("h2", "ppm", ind.h2),
        _row("smoke", "%/m", ind.smoke),
        _row("i_leak", "mA", ind.i_leak),
        _row("phase_asymmetry", "%", ind.phase_asymmetry),
    ]
    return "\n".join(rows)


def _zone_fields(rules: Rules) -> dict[str, Any]:
    if rules.guards.suppress_requires_confirmation:
        confirmation_policy = "The confirmation guard rejects suppression below this source count."
    else:
        confirmation_policy = "Below this source count, weigh the available evidence before suppressing."
    return {
        "zone": rules.zone,
        "indicators": rules.zone_indicators,
        "source_count": MIN_CONFIRMATION_SOURCES,
        "confirmation_policy": confirmation_policy,
    }


def _machine_fields(rules: Rules) -> dict[str, Any]:
    return {
        "critical": rules.critical,
        "overload": rules.overload,
        "improvement_pct": rules.critical.improvement_ratio * 100,
        "threshold_table": _machine_thresholds(rules),
    }


def _factory_fields(rules: Rules) -> dict[str, Any]:
    return {"factory": rules.factory}


def _fire_support_fields(rules: Rules) -> dict[str, Any]:
    return {}


_FIELDS: dict[str, Callable[[Rules], dict[str, Any]]] = {
    "machine": _machine_fields,
    "zone": _zone_fields,
    "factory": _factory_fields,
    "fire_support": _fire_support_fields,
}


def load_prompt(agent_type: str, rules: Rules) -> tuple[str, str]:
    """(system prompt, SHA-256 of that text) for an agent type."""
    if agent_type not in _FIELDS:
        raise ValueError(f"No system prompt for agent type {agent_type!r}")
    path = files("firesafety.agents.decision.llm").joinpath("prompts", f"{agent_type}.md")
    template = path.read_text("utf-8")
    text = template.format(**_FIELDS[agent_type](rules))
    return text, sha256(text.encode("utf-8")).hexdigest()
