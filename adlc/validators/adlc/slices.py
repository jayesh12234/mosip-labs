"""One slice at a time, a frozen workflow, rewind that keeps history, and links derived from the packets.

A task with no units is unchanged. The order is the dependency list on the manifest.

  python -m adlc slices plan --manifest <m> --units U1,U2:U1,U3:U1+U2
  python -m adlc slices next --manifest <m>
  python -m adlc slices approve --manifest <m> --id U1
  python -m adlc slices pace --manifest <m> --mode continue|each
  python -m adlc slices revise --manifest <m> --id U1
  python -m adlc slices accept --manifest <m> --id U1
  python -m adlc slices finding --manifest <m> --id U2 --text "..."
  python -m adlc slices sensor --repo <dir> --base <ref>
  python -m adlc slices links --manifest <m>
  python -m adlc slices section --packet <file> --heading AC-1
  python -m adlc slices rewind --manifest <m> --to <STATE> --note "..."
  python -m adlc slices accept-workflow --manifest <m>

  SLC-001  more than one unit is active
  SLC-002  the changed-file list could not be read, so the check widened     INFO
  SLC-003  the active unit depends on a unit that is not approved or accepted
  SLC-004  a later unit cannot start until the person chooses a pace
  SLC-005  the workflow changed after this task was pinned                    WARN
  SLC-006  three revisions are used; accept the unit as it is, or stop
  SLC-007  a cross-unit finding was recorded and did not spend a repair       INFO
  SLC-008  rewind target is unknown or is not behind the current state
  SLC-009  links derived from the packets                                      INFO
  SLC-010  which unit is active, or that none is ready                         INFO
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import manifest
from .gitio import changed_or_wide
from .result import BLOCK, INFO, WARN, Result
from .workspace import TERMINAL_OUTCOMES, TERMINAL_STATES

DONE = {"approved", "accepted"}
REVISIONS = 3
AC_ID = re.compile(r"\b(AC-\d+)\b")
FILE_REF = re.compile(r"`([^`\n]+\.[A-Za-z0-9]+)`")


def workflow_hash(task_type: str | None) -> str:
    """Hash of the state machine plus this task type's template. The pin is this value at task start."""
    digest = hashlib.sha256()
    digest.update(manifest.WORKFLOW.read_bytes())
    template = manifest.TEMPLATES / f"{task_type or manifest.DEFAULT_TYPE}.yaml"
    if template.is_file():
        digest.update(template.read_bytes())
    return digest.hexdigest()


def attach(doc: dict) -> dict:
    """Record the workflow hash on a new task. Existing pins are left as they are."""
    sl = doc.setdefault("slices", {})
    sl.setdefault("units", [])
    sl.setdefault("pace", "")
    sl.setdefault("revisions", {})
    sl.setdefault("cross_unit", [])
    sl.setdefault("links", {"edges": []})
    sl.setdefault("history", [])
    wf = sl.setdefault("workflow", {})
    if not wf.get("sha256"):
        wf["task_type"] = doc.get("task_type") or ""
        wf["sha256"] = workflow_hash(doc.get("task_type"))
    return doc


def enforce(doc: dict, res: Result) -> None:
    """Quiet when the task has no slices. A pin mismatch warns. Two active units, or a broken dependency, block."""
    sl = doc.get("slices") or {}
    if not isinstance(sl, dict):
        return
    pin = (sl.get("workflow") or {}).get("sha256")
    if pin and pin != workflow_hash(doc.get("task_type")):
        res.add("SLC-005", WARN, "the workflow changed after this task was pinned; it keeps the recorded hash until "
                "`adlc slices accept-workflow`")
    units = [u for u in sl.get("units") or [] if isinstance(u, dict)]
    if not units:
        return
    active = [u for u in units if u.get("status") == "active"]
    if len(active) > 1:
        res.add("SLC-001", BLOCK, "more than one unit is active: " + ", ".join(u.get("id", "?") for u in active))
    done = {u.get("id") for u in units if u.get("status") in DONE}
    for unit in active:
        missing = [d for d in unit.get("depends_on") or [] if d not in done]
        if missing:
            res.add("SLC-003", BLOCK, f"{unit.get('id')} depends on {', '.join(missing)}, which is not approved",
                    remediation="approve those units first")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load(path: str, res: Result) -> dict | None:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        res.add("SLC-008", BLOCK, f"cannot read manifest: {exc}")
        return None
    if not isinstance(doc, dict):
        res.add("SLC-008", BLOCK, "manifest is not an object")
        return None
    attach(doc)
    return doc


def _write(path: str, doc: dict, res: Result, done: str) -> Result:
    from .records import _save
    return _save(path, doc, res, done)


def _units(doc: dict) -> list[dict]:
    return doc["slices"]["units"]


def _find(units: list[dict], unit_id: str) -> dict | None:
    return next((u for u in units if u.get("id") == unit_id), None)


def _ready(units: list[dict]) -> list[dict]:
    done = {u.get("id") for u in units if u.get("status") in DONE}
    return [u for u in units if u.get("status") == "pending"
            and all(dep in done for dep in u.get("depends_on") or [])]


def _activate(doc: dict, res: Result) -> None:
    units = _units(doc)
    active = [u for u in units if u.get("status") == "active"]
    if active:
        res.add("SLC-010", INFO, f"active unit {active[0].get('id')}")
        return
    if any(u.get("status") in DONE for u in units) and not doc["slices"].get("pace"):
        res.add("SLC-004", BLOCK, "choose a pace after the first slice: adlc slices pace --mode continue|each")
        return
    ready = _ready(units)
    if not ready:
        res.add("SLC-010", INFO, "no unit is ready")
        return
    ready[0]["status"] = "active"
    res.add("SLC-010", INFO, f"started {ready[0].get('id')}")


def parse_units(spec: str) -> list[dict]:
    """`U1,U2:U1,U3:U1+U2` — an id, then optional dependencies joined with `+`."""
    units = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        ident, _, deps = part.partition(":")
        depends = [d.strip() for d in deps.split("+") if d.strip()] if deps else []
        units.append({"id": ident.strip(), "title": ident.strip(), "depends_on": depends, "status": "pending"})
    return units


def _cycle(units: list[dict]) -> bool:
    deps = {u["id"]: list(u.get("depends_on") or []) for u in units}
    seen: set[str] = set()
    stack: set[str] = set()

    def walk(node: str) -> bool:
        if node in stack:
            return True
        if node in seen:
            return False
        stack.add(node)
        for dep in deps.get(node, []):
            if walk(dep):
                return True
        stack.remove(node)
        seen.add(node)
        return False

    return any(walk(node) for node in deps)


def plan(path: str, spec: str) -> Result:
    res = Result("slices", inputs={"manifest": path, "action": "plan"})
    doc = _load(path, res)
    if doc is None:
        return res.finish()
    if any(u.get("status") in {"active", *DONE} for u in _units(doc)):
        res.add("SLC-001", BLOCK, "units already started; `adlc slices reset` archives the schedule, then plan again")
        return res.finish()
    units = parse_units(spec or "")
    if not units:
        res.add("SLC-001", BLOCK, "pass --units U1,U2:U1")
        return res.finish()
    ids = [u["id"] for u in units]
    if len(ids) != len(set(ids)) or any(not u["id"] for u in units):
        res.add("SLC-001", BLOCK, "each unit needs its own id")
        return res.finish()
    known = set(ids)
    missing = [d for u in units for d in u["depends_on"] if d not in known]
    if missing:
        res.add("SLC-003", BLOCK, "unknown dependency " + ", ".join(missing))
        return res.finish()
    if _cycle(units):
        res.add("SLC-003", BLOCK, "unit dependencies contain a cycle")
        return res.finish()
    doc["slices"]["units"] = units
    doc["slices"]["revisions"] = {u["id"]: 0 for u in units}
    doc["slices"]["pace"] = ""
    return _write(path, doc, res, f"planned {len(units)} unit(s)")


def reset_plan(path: str) -> Result:
    """Archive the unit schedule so a new plan can replace it. Rewind does not clear unit status."""
    res = Result("slices", inputs={"manifest": path, "action": "reset"})
    doc = _load(path, res)
    if doc is None:
        return res.finish()
    sl = doc["slices"]
    doc["slices"].setdefault("history", []).append({
        "at": _now(), "kind": "plan-reset",
        "units": sl.get("units") or [], "pace": sl.get("pace") or "",
        "revisions": sl.get("revisions") or {}, "cross_unit": sl.get("cross_unit") or [],
    })
    sl["units"] = []
    sl["pace"] = ""
    sl["revisions"] = {}
    sl["cross_unit"] = []
    return _write(path, doc, res, "archived the unit schedule")


def next_unit(path: str) -> Result:
    res = Result("slices", inputs={"manifest": path, "action": "next"})
    doc = _load(path, res)
    if doc is None:
        return res.finish()
    enforce(doc, res)
    if any(f.severity == BLOCK for f in res.findings):
        return res.finish()
    _activate(doc, res)
    if any(f.severity == BLOCK for f in res.findings):
        return res.finish()
    return _write(path, doc, res, "unit schedule")


def approve(path: str, unit_id: str) -> Result:
    res = Result("slices", inputs={"manifest": path, "action": "approve", "id": unit_id})
    doc = _load(path, res)
    if doc is None:
        return res.finish()
    unit = _find(_units(doc), unit_id)
    if unit is None or unit.get("status") != "active":
        res.add("SLC-001", BLOCK, f"{unit_id} is not the active unit")
        return res.finish()
    used = int((doc["slices"].get("revisions") or {}).get(unit_id) or 0)
    if used >= REVISIONS:
        res.add("SLC-006", BLOCK, f"{unit_id} has {used} revisions; `adlc slices accept --id {unit_id}` accepts it as it is")
        return res.finish()
    unit["status"] = "approved"
    if doc["slices"].get("pace") == "continue":
        _activate(doc, res)
    elif not doc["slices"].get("pace"):
        res.add("SLC-004", INFO, "first slice approved; choose `adlc slices pace --mode continue` or `--mode each`")
    if any(f.severity == BLOCK for f in res.findings):
        return res.finish()
    return _write(path, doc, res, f"approved {unit_id}")


def pace(path: str, mode: str) -> Result:
    res = Result("slices", inputs={"manifest": path, "action": "pace", "mode": mode})
    doc = _load(path, res)
    if doc is None:
        return res.finish()
    if mode not in ("continue", "each"):
        res.add("SLC-004", BLOCK, "pace is continue or each")
        return res.finish()
    if not any(u.get("status") in DONE for u in _units(doc)):
        res.add("SLC-004", BLOCK, "approve the first slice before choosing a pace")
        return res.finish()
    doc["slices"]["pace"] = mode
    if mode == "continue":
        _activate(doc, res)
    else:
        res.add("SLC-010", INFO, "pace is each; `adlc slices next` starts the following unit")
    return _write(path, doc, res, f"pace {mode}")


def revise(path: str, unit_id: str) -> Result:
    res = Result("slices", inputs={"manifest": path, "action": "revise", "id": unit_id})
    doc = _load(path, res)
    if doc is None:
        return res.finish()
    unit = _find(_units(doc), unit_id)
    if unit is None or unit.get("status") != "active":
        res.add("SLC-001", BLOCK, f"{unit_id} is not the active unit")
        return res.finish()
    count = int((doc["slices"].get("revisions") or {}).get(unit_id) or 0) + 1
    doc["slices"].setdefault("revisions", {})[unit_id] = count
    if count >= REVISIONS:
        res.add("SLC-006", INFO, f"{unit_id} revision {count}; the next approval is `adlc slices accept --id {unit_id}`")
    return _write(path, doc, res, f"revised {unit_id} ({count})")


def accept(path: str, unit_id: str) -> Result:
    res = Result("slices", inputs={"manifest": path, "action": "accept", "id": unit_id})
    doc = _load(path, res)
    if doc is None:
        return res.finish()
    unit = _find(_units(doc), unit_id)
    used = int((doc["slices"].get("revisions") or {}).get(unit_id) or 0) if doc else 0
    if unit is None or unit.get("status") != "active" or used < REVISIONS:
        res.add("SLC-006", BLOCK, f"accept {unit_id} only after {REVISIONS} revisions of the active unit")
        return res.finish()
    unit["status"] = "accepted"
    if doc["slices"].get("pace") == "continue":
        _activate(doc, res)
    return _write(path, doc, res, f"accepted {unit_id} as it is")


def finding(path: str, unit_id: str, text: str) -> Result:
    """A finding for another unit. It is stored for a person and does not spend a repair attempt."""
    res = Result("slices", inputs={"manifest": path, "action": "finding", "id": unit_id})
    doc = _load(path, res)
    if doc is None:
        return res.finish()
    if _find(_units(doc), unit_id) is None:
        res.add("SLC-007", BLOCK, f"no unit {unit_id}")
        return res.finish()
    if not text.strip():
        res.add("SLC-007", BLOCK, "pass --text")
        return res.finish()
    before = json.dumps(doc.get("repair") or {})
    doc["slices"].setdefault("cross_unit", []).append({"unit": unit_id, "text": text.strip(), "at": _now()})
    if json.dumps(doc.get("repair") or {}) != before:
        res.add("SLC-007", BLOCK, "a cross-unit finding changed the repair record")
        return res.finish()
    res.add("SLC-007", INFO, f"recorded for {unit_id}; repair attempts unchanged")
    return _write(path, doc, res, f"cross-unit finding for {unit_id}")


def sensor(repo: str, base: str) -> Result:
    res = Result("slices", inputs={"action": "sensor", "repo": repo, "base": base})
    if not repo or not base:
        return Result.not_run("slices", "sensor needs --repo and --base")
    try:
        mode, files, why = changed_or_wide(repo, base)
    except (RuntimeError, OSError) as exc:
        return Result.not_run("slices", f"changed files could not be listed: {exc}")
    if mode == "wide":
        res.add("SLC-002", INFO, f"changed files could not be read ({why}); {len(files)} tracked path(s) in scope")
    else:
        res.add("SLC-002", INFO, f"{len(files)} changed path(s)")
    res.inputs["mode"] = mode
    res.inputs["files"] = sorted(files)[:50]
    return res.finish()


def _packet_text(task: Path) -> str:
    folder = task / "packets"
    if not folder.is_dir():
        return ""
    parts = []
    for path in sorted(folder.glob("*.md")):
        if path.name == "links.md":
            continue
        try:
            parts.append(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    return "\n".join(parts)


def links(path: str) -> Result:
    """Read the packets and write the edges. The packets stay the source."""
    res = Result("slices", inputs={"manifest": path, "action": "links"})
    doc = _load(path, res)
    if doc is None:
        return res.finish()
    text = _packet_text(Path(path).parent)
    unit_ids = [u.get("id") for u in _units(doc) if u.get("id")]
    edges: list[dict] = []
    seen: set[tuple[str, str, str]] = set()

    def add(src: str, dst: str, kind: str) -> None:
        key = (src, dst, kind)
        if key not in seen:
            seen.add(key)
            edges.append({"src": src, "dst": dst, "kind": kind})

    for chunk in re.split(r"(?m)(?=^## )", text) or [text]:
        for match in AC_ID.finditer(chunk):
            for unit_id in unit_ids:
                if re.search(rf"\b{re.escape(unit_id)}\b", chunk):
                    add(match.group(1), unit_id, "ac-unit")
            for ref in FILE_REF.findall(chunk):
                add(match.group(1), ref, "ac-file")
        for unit_id in unit_ids:
            if re.search(rf"\b{re.escape(unit_id)}\b", chunk):
                for ref in FILE_REF.findall(chunk):
                    add(unit_id, ref, "unit-file")
    doc["slices"]["links"] = {"edges": edges}
    overview = Path(path).parent / "packets" / "links.md"
    overview.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Links", "", "Derived from the packets. Read one section with `adlc slices section`.", ""]
    lines.extend(f"- {edge['src']} -> {edge['dst']} ({edge['kind']})" for edge in edges)
    if not edges:
        lines.append("- none yet")
    overview.write_text("\n".join(lines) + "\n", encoding="utf-8")
    res.add("SLC-009", INFO, f"{len(edges)} edge(s) in {overview.name}")
    return _write(path, doc, res, f"derived {len(edges)} link(s)")


def section(packet: str, heading: str) -> Result:
    res = Result("slices", inputs={"action": "section", "packet": packet, "heading": heading})
    if not packet or not heading:
        return Result.not_run("slices", "section needs --packet and --heading")
    path = Path(packet)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return Result.not_run("slices", str(exc))
    want = heading.strip().lower()
    parts = re.split(r"(?m)^## ", text)
    body = ""
    for part in parts[1:]:
        title, _, rest = part.partition("\n")
        if title.strip().lower() == want or title.strip().lower().startswith(want + " "):
            body = rest.strip()
            break
    if not body:
        res.add("SLC-009", BLOCK, f"no section {heading} in {path.name}")
        return res.finish()
    res.add("SLC-009", INFO, body)
    return res.finish()


def rewind(path: str, to_state: str, note: str) -> Result:
    """Move back to `to_state`. Gates after it are cleared. Packets move aside and stay readable."""
    res = Result("slices", inputs={"manifest": path, "action": "rewind", "to": to_state})
    doc = _load(path, res)
    if doc is None:
        return res.finish()
    ctx = manifest.Ctx(doc)
    order = list(ctx.order)
    path_states = list(ctx.path)
    if to_state not in path_states:
        res.add("SLC-008", BLOCK, f"{to_state} is not on this task's path")
        return res.finish()
    current = doc.get("current_state")
    if current in {"FAILURE_TRIAGE", "S_ESCALATE"}:
        res.add("SLC-008", BLOCK, f"leave {current} with adlc manifest, not rewind")
        return res.finish()
    if current in TERMINAL_STATES or doc.get("outcome") in TERMINAL_OUTCOMES:
        res.add("SLC-008", BLOCK, "a closed task is not rewound")
        return res.finish()
    if current not in order:
        current = doc.get("resume_state")
    if current not in order or order.index(to_state) >= order.index(current):
        res.add("SLC-008", BLOCK, f"rewind goes to an earlier state than {doc.get('current_state')}")
        return res.finish()
    owners = manifest.gate_states()
    target = order.index(to_state)
    kept = []
    for gate in doc.get("gates") or []:
        if not isinstance(gate, dict):
            kept.append(gate)
            continue
        owner = owners.get(gate.get("gate"))
        if owner in order and order.index(owner) > target:
            continue
        kept.append(gate)
    stamp = _now()
    doc["slices"].setdefault("history", []).append({
        "at": stamp, "from": doc.get("current_state"), "to": to_state, "note": note.strip(),
        "gates": doc.get("gates") or [],
    })
    doc["gates"] = kept
    doc["current_state"] = to_state
    packets = Path(path).parent / "packets"
    dest = packets / "superseded" / (stamp.replace(":", "").replace("-", "") + "-" + uuid.uuid4().hex[:8])
    moved: list[tuple[Path, Path]] = []
    try:
        if packets.is_dir():
            for state in order[target + 1:]:
                src = packets / f"{state}.md"
                if src.is_file():
                    dest.mkdir(parents=True, exist_ok=True)
                    target_path = dest / src.name
                    src.rename(target_path)
                    moved.append((target_path, src))
    except OSError as exc:
        for target_path, src in reversed(moved):
            if target_path.exists() and not src.exists():
                target_path.rename(src)
        res.add("SLC-008", BLOCK, f"packets were not moved: {exc}")
        return res.finish()
    res.add("SLC-008", INFO, f"rewound to {to_state}; earlier packets are under packets/superseded/")
    saved = _write(path, doc, res, f"rewound to {to_state}")
    if saved.status != "PASS":
        for target_path, src in reversed(moved):
            if target_path.exists() and not src.exists():
                src.parent.mkdir(parents=True, exist_ok=True)
                target_path.rename(src)
    return saved


def accept_workflow(path: str) -> Result:
    res = Result("slices", inputs={"manifest": path, "action": "accept-workflow"})
    doc = _load(path, res)
    if doc is None:
        return res.finish()
    doc["slices"]["workflow"] = {"task_type": doc.get("task_type") or "", "sha256": workflow_hash(doc.get("task_type")),
                                 "accepted_at": _now()}
    return _write(path, doc, res, "accepted the current workflow")


def run(action: str, manifest_path: str | None = None, units: str | None = None, unit_id: str | None = None,
        mode: str | None = None, text: str = "", repo: str | None = None, base: str | None = None,
        packet: str | None = None, heading: str | None = None, to: str | None = None, note: str = "") -> Result:
    if action == "sensor":
        return sensor(repo or "", base or "")
    if action == "section":
        return section(packet or "", heading or "")
    if not manifest_path:
        return Result.not_run("slices", "pass --manifest")
    if action == "plan":
        return plan(manifest_path, units or "")
    if action == "reset":
        return reset_plan(manifest_path)
    if action == "next":
        return next_unit(manifest_path)
    if action == "approve":
        return approve(manifest_path, unit_id or "")
    if action == "pace":
        return pace(manifest_path, mode or "")
    if action == "revise":
        return revise(manifest_path, unit_id or "")
    if action == "accept":
        return accept(manifest_path, unit_id or "")
    if action == "finding":
        return finding(manifest_path, unit_id or "", text)
    if action == "links":
        return links(manifest_path)
    if action == "rewind":
        return rewind(manifest_path, to or "", note)
    if action == "accept-workflow":
        return accept_workflow(manifest_path)
    if action == "check":
        res = Result("slices", inputs={"manifest": manifest_path})
        doc = _load(manifest_path, res)
        if doc is None:
            return res.finish()
        enforce(doc, res)
        return res.finish()
    return Result.not_run("slices", f"unknown action {action}")
