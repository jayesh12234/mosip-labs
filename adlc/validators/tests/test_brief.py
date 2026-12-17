"""Handoff, bound exceptions, frozen base files, habit counts, and the closeout list."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from adlc import brief, exceptions, guard, manifest, records, usage
from adlc.result import Result


def _rules(res):
    return [f.rule_id for f in res.findings]


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _handoff(task: Path, state: str) -> None:
    (task / "packets").mkdir(exist_ok=True)
    sections = "\n\n".join(f"## {name}\n\n{state} is recorded.\n" for name in brief.SECTIONS)
    (task / "packets" / "HANDOFF.md").write_text(sections, encoding="utf-8")


def test_a_new_task_cannot_leave_a_state_without_a_handoff(tmp_path):
    doc = {"task_id": "t", "adlc_version": "1.3.0", "current_state": "IMPLEMENTATION"}
    path = tmp_path / "task-manifest.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    res = Result("manifest-transition")
    brief.on_transition(str(path), doc, "IMPLEMENTATION_REVIEW", res)
    assert "HND-001" in _rules(res)
    old = Result("manifest-transition")
    brief.on_transition(str(path), {**doc, "adlc_version": "1.2.0"}, "IMPLEMENTATION_REVIEW", old)
    assert "HND-001" not in _rules(old)
    start = Result("manifest-transition")
    brief.on_transition(str(path), {**doc, "current_state": "INTAKE"}, "INPUT_VALIDATION", start)
    assert "HND-001" not in _rules(start)
    _handoff(tmp_path, "IMPLEMENTATION")
    ready = Result("manifest-transition")
    brief.on_transition(str(path), doc, "IMPLEMENTATION_REVIEW", ready)
    assert "HND-001" not in _rules(ready)


def test_status_prints_facts_and_the_handoff(tmp_path):
    from adlc import task
    doc = task.skeleton("facts", "documentation")
    doc["scope"]["approved_paths"] = ["docs/**"]
    path = tmp_path / "task-manifest.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    _handoff(tmp_path, "INTAKE")
    text = records.status(str(path)).to_text()
    assert "STS-004" in text and "approved_paths: docs/**" in text and "## Objective" in text


def test_an_edited_exception_stops_applying(tmp_path):
    rec = {"action": "gate_exception", "gate": "secrets", "approver": "mohan", "reason": "the scan is waived",
           "scope": "secrets", "timestamp": "2026-12-09T00:00:00Z", "follow_up": "MOSIP-9"}
    assert exceptions.live(rec)
    exceptions.bind(rec)
    assert exceptions.live(rec)
    rec["reason"] = "a different reason"
    assert not exceptions.live(rec)


def test_frozen_base_file_is_refused_and_a_new_file_is_not(tmp_path):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "Old.java").write_text("class Old {}\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _git(repo, "-c", "user.email=t@example.org", "-c", "user.name=T", "add", "src/Old.java")
    _git(repo, "-c", "user.email=t@example.org", "-c", "user.name=T", "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / ".adlc").mkdir()
    (repo / ".adlc" / "module.yaml").write_text("module: demo\nfrozen:\n  - src/**\n", encoding="utf-8")
    (repo / "src" / "New.java").write_text("class New {}\n", encoding="utf-8")
    manifest_path = tmp_path / "task-manifest.json"
    doc = {"task_id": "t", "adlc_version": "1.3.0",
           "scope": {"base_commit": base, "approved_paths": ["src/**"],
                     "repositories": [{"path": str(repo)}]}}
    manifest_path.write_text(json.dumps(doc), encoding="utf-8")
    old = guard.check_write("src/Old.java", str(manifest_path), cwd=str(repo))
    new = guard.check_write("src/New.java", str(manifest_path), cwd=str(repo))
    assert "GRD-022" in _rules(old) and old.status == "FAIL"
    assert "GRD-022" not in _rules(new)
    from adlc.exceptions import bind
    doc["exceptions"] = [{"action": "gate_exception", "gate": "frozen_file", "approver": "mohan",
                          "reason": "this revision replaces the merged file", "scope": "src/Old.java",
                          "timestamp": "2026-12-09T00:00:00Z", "follow_up": "MOSIP-9"}]
    bind(doc["exceptions"][0])
    manifest_path.write_text(json.dumps(doc), encoding="utf-8")
    allowed = guard.check_write("src/Old.java", str(manifest_path), cwd=str(repo))
    assert "GRD-022" not in _rules(allowed)
    doc["exceptions"][0].pop("bound_sha256")
    manifest_path.write_text(json.dumps(doc), encoding="utf-8")
    stripped = guard.check_write("src/Old.java", str(manifest_path), cwd=str(repo))
    assert "GRD-022" in _rules(stripped)


def test_a_longer_state_name_does_not_satisfy_the_handoff(tmp_path):
    doc = {"task_id": "t", "adlc_version": "1.3.0", "current_state": "IMPLEMENTATION"}
    path = tmp_path / "task-manifest.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    _handoff(tmp_path, "IMPLEMENTATION_REVIEW")
    problems = brief.handoff_problems(str(path), doc)
    assert any("does not name IMPLEMENTATION" in item for item in problems)


def test_habit_counts_and_the_ledger(tmp_path):
    transcript = tmp_path / "session.jsonl"
    transcript.write_text("\n".join([
        json.dumps({"timestamp": "2026-12-09T00:00:00Z", "message": {"content": [
            {"type": "tool_use", "name": "Read", "input": {"file_path": "src/A.java"}},
            {"type": "tool_use", "name": "Read", "input": {"file_path": "src/A.java", "offset": 1}},
            {"type": "tool_use", "name": "Bash", "input": {"command": "sed -i s/a/b/ src/A.java"}},
            {"type": "tool_use", "name": "Bash", "input": {"command": "cat <<EOF\ntee\nEOF"}},
        ]}}),
        json.dumps({"timestamp": "2026-12-09T00:00:00Z", "message": {"content": "please tee this"}}),
    ]) + "\n", encoding="utf-8")
    sub = tmp_path / "session" / "subagents"
    sub.mkdir(parents=True)
    (sub / "one.jsonl").write_text(json.dumps({
        "timestamp": "2026-12-09T00:00:00Z",
        "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": "src/B.java"}}]},
    }) + "\n", encoding="utf-8")
    counts = usage.habit_counts([str(transcript)])
    assert counts["whole_reads"] == 2 and counts["shell_writes"] == 1
    window = usage.habit_counts([str(transcript)], start=usage._ts("2026-12-10T00:00:00Z"),
                                end=usage._ts("2026-12-11T00:00:00Z"))
    assert window == {"whole_reads": 0, "shell_writes": 0}
    root = tmp_path / "tasks"
    for name, spent in (("a", 10), ("b", 15)):
        folder = root / name
        folder.mkdir(parents=True)
        (folder / "usage.json").write_text(json.dumps({
            "task_id": name, "overall": {"weighted": spent}, "models": ["one"],
        }), encoding="utf-8")
    res = usage.ledger(str(root))
    assert res.status == "PASS" and "USE-021" in _rules(res)
    saved = json.loads((root / "usage-ledger.json").read_text(encoding="utf-8"))
    assert saved["weighted"] == 25 and saved["models"] == ["one"]
    assert "message" not in json.dumps(saved)


def test_housekeeping_blocks_a_missing_handoff_and_warns_on_the_rest(tmp_path):
    doc = {"task_id": "t", "adlc_version": "1.3.0", "current_state": "PR_CLOSEOUT",
           "reviews": {"findings": {"implementation_review": [{"id": "F-1", "status": "open"}]}}}
    path = tmp_path / "task-manifest.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    missing = brief.housekeeping(str(path))
    assert missing.status == "FAIL" and "HND-001" in _rules(missing)
    _handoff(tmp_path, "PR_CLOSEOUT")
    warned = brief.housekeeping(str(path))
    assert warned.status == "PASS" and _rules(warned).count("CLS-001") == 2
