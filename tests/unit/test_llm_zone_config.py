from hashlib import sha256
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from firesafety.agents.decision.llm.prompts import load_prompt
from firesafety.agents.decision.llm.render import render_zone_context
from firesafety.common.config import load_llm_config
from helpers.contexts import RULES, zctx

CONFIG = Path(__file__).resolve().parents[2] / "config"


def test_llm_settings_defaults_and_overrides(tmp_path):
    settings = load_llm_config(CONFIG, {})
    assert settings.base_url == "http://localhost:11434"
    assert settings.model == "qwen2.5:7b-instruct-q4_K_M"
    env = {"OLLAMA_BASE_URL": "http://gpu:11434", "LLM_MODEL": "qwen2.5:3b-instruct-q4_K_M"}
    override = load_llm_config(CONFIG, env)
    assert override.model == env["LLM_MODEL"] and override.base_url == env["OLLAMA_BASE_URL"]
    with pytest.raises(ValidationError):
        load_llm_config(CONFIG, {"LLM_PROVIDER": "unknown"})
    (tmp_path / "llm.yaml").write_text((CONFIG / "llm.yaml").read_text() + "\nmisspelled: 1\n")
    with pytest.raises(ValidationError, match="misspelled"):
        load_llm_config(tmp_path, {})


def test_rendered_zone_retains_threshold_precision_and_fields():
    ctx = zctx()
    ctx.zone_sensors.h2 = 50.04
    data = yaml.safe_load(render_zone_context(ctx))
    assert set(data) == set(ctx.model_dump())
    assert data["zone_sensors"]["h2_ppm"] == 50.04
    assert data["zone_sensors"]["co_ppm"] == "n/a"
    machine = ctx.model_dump(mode="json")["machines"]["SZ-07"]
    assert data["machines"]["SZ-07"] == {k: "n/a" if v is None else v for k, v in machine.items()}


def test_prompt_tracks_rules_and_hashes_rendered_text():
    prompt, digest = load_prompt("zone", RULES)
    assert digest == sha256(prompt.encode()).hexdigest()
    assert "{" not in prompt and "}" not in prompt
    rules = RULES.model_copy(update={"zone": RULES.zone.model_copy(update={"derate_percent": 61})})
    changed, second_digest = load_prompt("zone", rules)
    assert changed != prompt and digest != second_digest
    assert "61%" in changed
