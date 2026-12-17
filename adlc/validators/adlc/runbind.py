"""A passing run gate has to cite an `adlc run` record whose log hash matches the log.

  python -m adlc run-bind --manifest <task-manifest.json>

  RB-001  a PASS on build, unit_tests, component_tests, system_tests, or dependency_security
          has no evidence ref that is a bound run record (log_sha256 matches the log, exit 0)
"""
from __future__ import annotations

import json
from pathlib import Path

from .evidence import log_sha256
from .result import BLOCK, Result

RUN_GATES = ("build", "unit_tests", "component_tests", "system_tests", "dependency_security")


def _load_record(ref: str, task: Path, seen: set[str] | None = None) -> tuple[dict | None, str]:
    seen = seen if seen is not None else set()
    key = str(ref)
    if key in seen:
        return None, f"{ref} repeats"
    seen.add(key)
    path = Path(ref)
    if not path.is_absolute():
        path = task / ref
    if not path.is_file():
        return None, f"{ref} is not a file"
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return None, f"{path.name} is not a run record: {e}"
    if not isinstance(rec, dict):
        return None, f"{path.name} is not an adlc run record"
    nested = rec.get("inputs", {}).get("records") if isinstance(rec.get("inputs"), dict) else None
    if "exit_code" not in rec and isinstance(nested, list) and nested:
        reasons = []
        for item in nested:
            found, why = _load_record(str(item), task, seen)
            if found is not None:
                return found, ""
            reasons.append(why)
        return None, "; ".join(reasons) or f"{path.name} names no bound run"
    if "command" not in rec or "exit_code" not in rec:
        return None, f"{path.name} is not an adlc run record"
    if rec.get("stopped"):
        return None, f"{path.name} was stopped"
    if rec.get("exit_code") != 0:
        return None, f"{path.name} exit code is {rec.get('exit_code')}"
    recorded = rec.get("log_sha256")
    log_path = rec.get("log")
    if not recorded or not log_path or not Path(log_path).is_file():
        return None, f"{path.name} has no log_sha256 bound to a log file"
    try:
        actual = log_sha256(Path(log_path))
    except OSError as e:
        return None, f"{path.name} log cannot be hashed: {e}"
    if actual != recorded:
        return None, f"{path.name} log_sha256 does not match the log"
    return rec, ""


def run(manifest_path: str) -> Result:
    res = Result("run-bind", inputs={"manifest": manifest_path})
    path = Path(manifest_path)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return Result.not_run("run-bind", f"cannot read manifest: {e}")
    task = path.parent
    gates = [g for g in doc.get("gates") or [] if isinstance(g, dict) and g.get("gate") in RUN_GATES and g.get("status") == "PASS"]
    res.inputs["gates"] = [g.get("gate") for g in gates]
    for gate in gates:
        refs = [str(r) for r in (gate.get("evidence_refs") or []) if r]
        reasons = []
        bound = False
        for ref in refs:
            _rec, why = _load_record(ref, task)
            if why:
                reasons.append(why)
            else:
                bound = True
                break
        if not bound:
            detail = "; ".join(reasons) if reasons else "no evidence_refs"
            res.add("RB-001", BLOCK, f"{gate.get('gate')} PASS is not bound to an adlc run record ({detail})",
                    path=f"$.gates[{gate.get('gate')}]",
                    remediation="adlc run --repo <repo> --out <task>/evidence/<gate>.json -- <command>, "
                                "then cite that file in the gate's evidence_refs")
    return res.finish()
