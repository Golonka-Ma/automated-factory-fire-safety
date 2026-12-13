"""Load a packaged system prompt and hash the text actually sent to the model."""

from hashlib import sha256
from importlib.resources import files

from firesafety.agents.decision.deterministic.zone import MIN_CONFIRMATION_SOURCES
from firesafety.common.config import Rules


def load_prompt(agent_type: str, rules: Rules) -> tuple[str, str]:
    if agent_type != "zone":
        raise ValueError(f"No system prompt for agent type {agent_type!r}")

    template = files("firesafety.agents.decision.llm").joinpath("prompts", "zone.md").read_text("utf-8")
    if rules.guards.suppress_requires_confirmation:
        confirmation_policy = "The confirmation guard rejects suppression below this source count."
    else:
        confirmation_policy = "Below this source count, weigh the available evidence before suppressing."

    text = template.format(
        zone=rules.zone,
        indicators=rules.zone_indicators,
        source_count=MIN_CONFIRMATION_SOURCES,
        confirmation_policy=confirmation_policy,
    )
    return text, sha256(text.encode("utf-8")).hexdigest()
