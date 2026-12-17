"""A hard dependency that names a consumer contract must have a bound passing run of that contract.

  python -m adlc rehearse --manifest <task-manifest.json>

The record is `evidence/rehearsal-<sha[:12]>.json`, produced by `adlc run` (it carries log_sha256).
A dependency with no `contract` is recorded and skipped: the SHA check stays in dependencies-merged.

  RHR-001  contract is set and the rehearsal record is missing or not a bound passing run
"""
from __future__ import annotations

import json
from pathlib import Path

from .result import BLOCK, INFO, Result
from .runbind import _load_record


def run(manifest_path: str) -> Result:
    res = Result("rehearse", inputs={"manifest": manifest_path})
    path = Path(manifest_path)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return Result.not_run("rehearse", f"cannot read manifest: {e}")
    rows = [r for r in (doc.get("hard_dependencies") or []) if isinstance(r, dict)]
    res.inputs["dependencies"] = len(rows)
    for i, row in enumerate(rows):
        contract = str(row.get("contract") or "").strip()
        sha = str(row.get("sha") or "").strip()
        if not contract:
            res.add("RHR-003", INFO, f"hard dependency {i} has no contract; consumer rehearsal is not required",
                    path=f"$.hard_dependencies[{i}]")
            continue
        if not sha:
            res.add("RHR-001", BLOCK, f"hard dependency {i} names a contract but no commit sha",
                    path=f"$.hard_dependencies[{i}]",
                    remediation="record the consumer commit sha, then adlc run of its contract")
            continue
        record = (path.parent / "evidence" / f"rehearsal-{sha[:12]}.json").resolve()
        rec, why = _load_record(str(record), path.parent)
        if not why and rec is not None:
            recorded = " ".join(str(x) for x in rec["argv"]) if isinstance(rec.get("argv"), list) and rec.get("argv") else str(rec.get("command") or "")
            if " ".join(recorded.split()) != " ".join(contract.split()):
                why = f"recorded command {recorded!r} is not the contract"
        if why:
            res.add("RHR-001", BLOCK,
                    f"consumer contract for {sha[:12]} is not a bound passing run ({why})",
                    path=str(record), evidence=contract,
                    remediation=f"adlc run --repo <consumer> --out {record} -- {contract}")
    return res.finish()
