"""Every workflow state names a model strength, and each agent contract uses that strength's Claude id."""
from pathlib import Path

import yaml

from adlc import models

ROOT = Path(__file__).resolve().parents[2]


def test_every_state_has_a_strength_and_a_high_risk_task_uses_top():
    workflow = yaml.safe_load((ROOT / "core" / "workflow.yaml").read_text(encoding="utf-8"))
    states = list(workflow["states"]) + list(workflow["special_states"])
    for state in states:
        assert models.for_state(state) in {"top", "mid", "small"}, state
    assert models.for_state("REQUIREMENT_ANALYSIS") == "top"
    assert models.for_state("IMPLEMENTATION") == "top"
    assert models.for_state("KNOWLEDGE_UPDATE") == "top"
    assert models.model_for("IMPLEMENTATION") == "opus"
    assert models.for_state("KNOWLEDGE_UPDATE", "L4") == "top"
    assert models.recommend("top") == "opus"
    assert models.recommend("mid") == "sonnet"
    assert models.recommend("small") == "haiku"


def test_agent_contracts_name_the_recommended_model():
    spec = models.load()
    for path in (ROOT / "agents").rglob("*.md"):
        text = path.read_text(encoding="utf-8")
        name = next(line.split(":", 1)[1].strip() for line in text.splitlines() if line.startswith("name:"))
        level = spec["agents"][name]
        assert f"model: {models.recommend(level)}" in text, name


def test_a_module_file_sets_one_state_before_the_run(tmp_path):
    assert models.set_model(tmp_path, "NO_SUCH", "sonnet").status == "FAIL"
    res = models.set_model(tmp_path, "IMPLEMENTATION", "sonnet")
    assert res.status == "PASS"
    assert models.model_for("IMPLEMENTATION", root=tmp_path) == "sonnet"
    assert models.model_for("DESIGN", root=tmp_path) == "opus"
    shown = "\n".join(f.evidence or "" for f in models.show(tmp_path).findings)
    assert "IMPLEMENTATION sonnet" in shown and "DESIGN opus (default)" in shown
