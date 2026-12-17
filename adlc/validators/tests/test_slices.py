"""Units, pace, a frozen workflow, rewind, derived links, and a wider check when the diff cannot be read."""
from __future__ import annotations

import json
import subprocess

from adlc import manifest, slices, task
from adlc.gitio import changed_or_wide
from adlc.result import Result


def _rules(res):
    return [f.rule_id for f in res.findings]


def _manifest(tmp_path, doc):
    path = tmp_path / "task-manifest.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return str(path)


def test_one_unit_runs_until_the_pace_is_chosen(tmp_path):
    path = _manifest(tmp_path, task.skeleton("slice-1", "feature"))
    assert slices.plan(path, "U1,U2:U1").status == "PASS"
    started = slices.next_unit(path)
    assert started.status == "PASS" and "started U1" in started.findings[-1].message or any(
        "started U1" in f.message for f in started.findings)
    again = slices.next_unit(path)
    assert any("active unit U1" in f.message for f in again.findings)
    approved = slices.approve(path, "U1")
    assert approved.status == "PASS"
    doc = json.loads((tmp_path / "task-manifest.json").read_text(encoding="utf-8"))
    assert doc["slices"]["units"][0]["status"] == "approved"
    assert doc["slices"]["units"][1]["status"] == "pending"
    blocked = slices.next_unit(path)
    assert blocked.status == "FAIL" and "SLC-004" in _rules(blocked)
    each = slices.pace(path, "each")
    assert each.status == "PASS"
    nxt = slices.next_unit(path)
    assert any("started U2" in f.message for f in nxt.findings)


def test_continue_starts_the_next_unit_and_three_revisions_need_accept(tmp_path):
    path = _manifest(tmp_path, task.skeleton("slice-2", "bug-fix"))
    slices.plan(path, "U1,U2:U1")
    slices.next_unit(path)
    slices.approve(path, "U1")
    moved = slices.pace(path, "continue")
    assert any("started U2" in f.message for f in moved.findings)
    for _ in range(3):
        assert slices.revise(path, "U2").status == "PASS"
    assert slices.approve(path, "U2").status == "FAIL"
    assert slices.accept(path, "U2").status == "PASS"


def test_cross_unit_finding_does_not_spend_a_repair(tmp_path):
    path = _manifest(tmp_path, task.skeleton("slice-3", "feature"))
    slices.plan(path, "U1,U2:U1")
    before = json.loads((tmp_path / "task-manifest.json").read_text(encoding="utf-8"))["repair"]
    res = slices.finding(path, "U2", "the contract belongs to U2")
    after = json.loads((tmp_path / "task-manifest.json").read_text(encoding="utf-8"))
    assert res.status == "PASS" and "SLC-007" in _rules(res)
    assert after["repair"] == before
    assert after["slices"]["cross_unit"][0]["unit"] == "U2"


def test_workflow_pin_warns_until_the_person_accepts_it(tmp_path):
    doc = task.skeleton("slice-4", "feature")
    doc["slices"]["workflow"]["sha256"] = "0" * 64
    path = _manifest(tmp_path, doc)
    res = Result("slices")
    slices.enforce(json.loads((tmp_path / "task-manifest.json").read_text(encoding="utf-8")), res)
    assert "SLC-005" in _rules(res) and res.status == "PASS"
    assert slices.accept_workflow(path).status == "PASS"
    fresh = Result("slices")
    slices.enforce(json.loads(Path_read(path)), fresh)
    assert "SLC-005" not in _rules(fresh)


def Path_read(path):
    from pathlib import Path
    return Path(path).read_text(encoding="utf-8")


def test_rewind_keeps_the_packet_and_drops_later_gates(tmp_path):
    doc = task.skeleton("slice-5", "feature")
    doc["current_state"] = "IMPLEMENTATION"
    doc["gates"] = [
        {"gate": "input_readiness", "status": "PASS"},
        {"gate": "build", "status": "PASS"},
    ]
    path = _manifest(tmp_path, doc)
    packet = tmp_path / "packets"
    packet.mkdir()
    (packet / "IMPLEMENTATION.md").write_text("the slice\n", encoding="utf-8")
    res = slices.rewind(path, "DESIGN", "use the smaller design")
    assert res.status == "PASS"
    saved = json.loads((tmp_path / "task-manifest.json").read_text(encoding="utf-8"))
    assert saved["current_state"] == "DESIGN"
    assert [g["gate"] for g in saved["gates"]] == ["input_readiness"]
    assert saved["slices"]["history"][0]["note"] == "use the smaller design"
    assert not (packet / "IMPLEMENTATION.md").exists()
    kept = list((packet / "superseded").rglob("IMPLEMENTATION.md"))
    assert kept and kept[0].read_text(encoding="utf-8") == "the slice\n"


def test_links_come_from_the_packet_text(tmp_path):
    doc = task.skeleton("slice-6", "feature")
    path = _manifest(tmp_path, doc)
    slices.plan(path, "U1,U2")
    packets = tmp_path / "packets"
    packets.mkdir(exist_ok=True)
    (packets / "REQUIREMENT_ANALYSIS.md").write_text(
        "## AC-1\n\nThe story is U1 in `src/A.java`.\n\n## AC-2\n\nU2 in `src/B.java`.\n", encoding="utf-8")
    (packets / "links.md").write_text("## AC-9\n\nU9 in `src/Z.java`.\n", encoding="utf-8")
    res = slices.links(path)
    assert res.status == "PASS"
    overview = (packets / "links.md").read_text(encoding="utf-8")
    assert "AC-1 -> U1" in overview and "U1 -> src/A.java" in overview
    assert "AC-1 -> U2" not in overview and "AC-9" not in overview
    section = slices.section(str(packets / "REQUIREMENT_ANALYSIS.md"), "AC-1")
    assert section.status == "PASS" and "src/A.java" in section.findings[0].message


def test_reset_archives_a_started_plan(tmp_path):
    doc = task.skeleton("slice-reset", "feature")
    path = _manifest(tmp_path, doc)
    slices.plan(path, "U1")
    slices.next_unit(path)
    blocked = slices.plan(path, "U2")
    assert blocked.status == "FAIL"
    assert slices.reset_plan(path).status == "PASS"
    assert slices.plan(path, "U2").status == "PASS"


def test_unknown_diff_is_not_an_empty_pass(tmp_path):
    res = slices.sensor(str(tmp_path), "HEAD")
    assert res.status == "NOT_RUN"


def test_wide_scan_includes_untracked_files(tmp_path):
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "secret.txt").write_text("token\n", encoding="utf-8")
    mode, files, why = changed_or_wide(tmp_path, "missing-base")
    assert mode == "wide" and why and "secret.txt" in files


def test_two_active_units_block(tmp_path):
    doc = task.skeleton("slice-7", "feature")
    doc["slices"]["units"] = [
        {"id": "U1", "depends_on": [], "status": "active"},
        {"id": "U2", "depends_on": [], "status": "active"},
    ]
    res = Result("slices")
    slices.enforce(doc, res)
    res.finish()
    assert res.status == "FAIL" and "SLC-001" in _rules(res)


def test_manifest_check_still_passes_a_task_with_no_work_on_units():
    doc = task.skeleton("slice-8", "documentation")
    res = Result("manifest")
    manifest_doc = doc
    from adlc.manifest import _semantic
    _semantic(manifest_doc, res)
    assert "SLC-001" not in _rules(res) and "SLC-005" not in _rules(res)
