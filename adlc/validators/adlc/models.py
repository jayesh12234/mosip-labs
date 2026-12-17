"""Which model tier an agent should run on. Packs override core/models.yaml by shipping the same keys."""
from __future__ import annotations

from pathlib import Path

import yaml

CORE = Path(__file__).resolve().parents[2] / "core" / "models.yaml"


def load(path: Path = CORE) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def tier(agent: str, risk: str = "", spec: dict | None = None) -> str:
    spec = load() if spec is None else spec
    tiers = spec.get("tiers") or {}
    chosen = (spec.get("agents") or {}).get(agent) or spec.get("default") or "mid"
    escalated = (spec.get("risk") or {}).get(risk)
    if escalated:
        chosen = escalated
    return str(tiers.get(chosen, chosen))


def for_state(state: str, risk: str = "", spec: dict | None = None) -> str:
    spec = load() if spec is None else spec
    named = (spec.get("states") or {}).get(state)
    levels = spec.get("tiers") or {}
    if named in levels:
        chosen = named
        escalated = (spec.get("risk") or {}).get(risk)
        if escalated:
            chosen = escalated
        return str(levels.get(chosen, chosen))
    agent = named or "orchestrator"
    return tier(agent, risk, spec)


def recommend(level: str, spec: dict | None = None) -> str:
    """Claude model id for a strength. Any other string is already a model id."""
    spec = load() if spec is None else spec
    return str((spec.get("recommend") or {}).get(level) or level)


def user_file(root: Path | str) -> Path:
    return Path(root) / ".adlc" / "models.yaml"


def module_root(manifest_path: str | Path | None) -> Path | None:
    """The checkout that holds the task, when the manifest lives in `<clone>/.adlc-work/tasks/<id>/`."""
    if not manifest_path:
        return None
    path = Path(manifest_path).resolve()
    if len(path.parents) > 3 and path.parents[2].name == ".adlc-work":
        return path.parents[3]
    return None


def user_states(root: Path | str | None) -> dict:
    if root is None:
        return {}
    path = user_file(root)
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return {}
    states = data.get("states") if isinstance(data, dict) else None
    return {str(k): str(v) for k, v in (states or {}).items() if v}


def model_for(state: str, risk: str = "", spec: dict | None = None, root: Path | str | None = None) -> str:
    """The model id for this state. The module file wins. Otherwise every state is top."""
    spec = load() if spec is None else spec
    chosen = user_states(root).get(state)
    if chosen:
        return recommend(chosen, spec)
    return recommend(for_state(state, risk, spec), spec)


def show(root: Path | str) -> Result:
    from .result import INFO, Result
    spec = load()
    chosen = user_states(root)
    res = Result("models", inputs={"file": str(user_file(root))})
    lines = []
    for state in spec.get("states") or {}:
        if state in chosen:
            lines.append(f"{state} {model_for(state, root=root)} (.adlc/models.yaml)")
        else:
            lines.append(f"{state} {model_for(state, root=root)} (default)")
    res.add("MDL-002", INFO, "set a state before the run with adlc models set --state <STATE> --model <id>",
            evidence="\n".join(lines))
    return res.finish()


def set_model(root: Path | str, state: str, model: str) -> Result:
    from .result import BLOCK, Result
    res = Result("models", inputs={"file": str(user_file(root)), "state": state, "model": model})
    spec = load()
    known = spec.get("states") or {}
    if state not in known:
        res.add("MDL-001", BLOCK, f"unknown state {state!r}",
                remediation="use a state name from adlc models")
        return res.finish()
    model = (model or "").strip()
    if not model:
        res.add("MDL-001", BLOCK, "pass --model <id>, or top, mid, or small")
        return res.finish()
    path = user_file(root)
    current = {}
    if path.is_file():
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            loaded = {}
        if isinstance(loaded, dict) and isinstance(loaded.get("states"), dict):
            current = {str(k): str(v) for k, v in loaded["states"].items()}
    current[state] = model
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"states": current}, sort_keys=True), encoding="utf-8", newline="\n")
    res.summary = f"{state} {recommend(model, spec)}"
    return res.finish()
