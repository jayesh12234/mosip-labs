"""A Jira list is one bug-fix task each. The next bug starts only after a pull request is recorded."""
from __future__ import annotations

import json
import subprocess

from adlc import queue, records, workspace


def _rules(res):
    return [f.rule_id for f in res.findings]


def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("ADLC_TASKS", str(tmp_path))
    monkeypatch.delenv("ADLC_TASK_MANIFEST", raising=False)


def _doc(tmp_path, task_id):
    return json.loads((tmp_path / task_id / "task-manifest.json").read_text(encoding="utf-8"))


def test_a_list_becomes_one_task_each_and_stays_on_the_first(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    added = queue.add([
        "https://mosip.atlassian.net/browse/MOSIP-10",
        "MOSIP-11",
    ], base="upstream/develop")
    assert added.status == "PASS"
    assert _doc(tmp_path, "MOSIP-10")["task_type"] == "bug-fix"
    assert _doc(tmp_path, "MOSIP-10")["tracker"]["system"] == "jira"
    assert _doc(tmp_path, "MOSIP-11")["tracker"]["key"] == "MOSIP-11"
    assert _doc(tmp_path, "MOSIP-10")["current_state"] == "INTAKE"
    saved = json.loads(queue.queue_path().read_text(encoding="utf-8"))
    assert [item["status"] for item in saved["items"]] == ["current", "open"]
    assert workspace.active_file().read_text(encoding="utf-8").strip() == "MOSIP-10"
    stayed = queue.advance()
    assert "QUE-003" in _rules(stayed)
    assert json.loads(queue.queue_path().read_text(encoding="utf-8"))["items"][1]["status"] == "open"
    rejected = queue.add(["not-a-jira"])
    assert "QUE-001" in _rules(rejected)


def test_a_blocked_bug_is_parked_and_the_next_does_not_start(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    queue.add(["MOSIP-20", "MOSIP-21"])
    doc = _doc(tmp_path, "MOSIP-20")
    doc["current_state"] = "WAITING_FOR_USER"
    (tmp_path / "MOSIP-20" / "task-manifest.json").write_text(json.dumps(doc), encoding="utf-8")
    parked = queue.advance()
    assert parked.status == "FAIL"
    assert "QUE-004" in _rules(parked)
    items = json.loads(queue.queue_path().read_text(encoding="utf-8"))["items"]
    assert items[0]["status"] == "parked" and items[1]["status"] == "open"
    again = queue.advance()
    assert again.status == "FAIL"
    assert json.loads(queue.queue_path().read_text(encoding="utf-8"))["items"][1]["status"] == "open"
    resumed = queue.resume("MOSIP-20")
    assert resumed.status == "PASS"
    assert json.loads(queue.queue_path().read_text(encoding="utf-8"))["items"][0]["status"] == "current"


def test_a_pull_request_moves_the_queue_without_an_approval_or_a_state_change(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    queue.add(["MOSIP-30", "MOSIP-31"], fast=True)
    assert _doc(tmp_path, "MOSIP-30")["task_type"] == "bug-fix-fast"
    moved = queue.run("pr", pr_url="https://github.com/mosip/example/pull/9")
    assert moved.status == "PASS"
    first = _doc(tmp_path, "MOSIP-30")
    assert first["github"]["pull_request"] == "https://github.com/mosip/example/pull/9"
    assert first["approvals"] == []
    assert first["current_state"] == "INTAKE"
    items = json.loads(queue.queue_path().read_text(encoding="utf-8"))["items"]
    assert items[0]["status"] == "done" and items[1]["status"] == "current"
    assert workspace.active_file().read_text(encoding="utf-8").strip() == "MOSIP-31"
    assert any("worktree" in f.message for f in moved.findings)
    refused = queue.record_pr("http://example.com/not-a-pr")
    assert refused.status == "FAIL"


def test_a_later_bug_reuses_the_repo_note(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    queue.add(["MOSIP-40", "MOSIP-41"])
    first = (tmp_path / "MOSIP-40" / "packets" / "REPO.md").read_text(encoding="utf-8")
    second = (tmp_path / "MOSIP-41" / "packets" / "REPO.md").read_text(encoding="utf-8")
    assert "Run `adlc discover` once" in first
    assert "Do not run `adlc discover`" in second
    repo = tmp_path / "module"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    context = repo / ".adlc" / "development" / "local-context.md"
    context.parent.mkdir(parents=True)
    context.write_text("build: mvn -q test\n", encoding="utf-8")
    tasks = tmp_path / "with-context"
    tasks.mkdir()
    monkeypatch.setenv("ADLC_TASKS", str(tasks))
    shared = queue.add(["MOSIP-42"], repos=[str(repo)])
    assert shared.status == "PASS"
    text = (tasks / "MOSIP-42" / "packets" / "REPO.md").read_text(encoding="utf-8")
    assert "Do not run `adlc discover`" in text
    assert "local-context.md" in text
    listed = queue.status()
    assert "QUE-008" in _rules(listed)
    shown = records.status(str(tasks / "MOSIP-42" / "task-manifest.json"))
    assert any("repo note:" in f.message and "Do not run `adlc discover`" in f.message for f in shown.findings)


def test_a_query_string_does_not_become_the_tracker_key(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    added = queue.add(["https://mosip.atlassian.net/browse/MOSIP-10?foo=bar"])
    assert added.status == "PASS"
    tracker = _doc(tmp_path, "MOSIP-10")["tracker"]
    assert tracker["key"] == "MOSIP-10"
    assert tracker["url"].endswith("MOSIP-10?foo=bar")


def test_a_new_bug_stays_open_while_one_is_parked(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    queue.add(["MOSIP-50"])
    queue.park()
    added = queue.add(["MOSIP-51"])
    assert added.status == "PASS"
    items = json.loads(queue.queue_path().read_text(encoding="utf-8"))["items"]
    assert items[0]["status"] == "parked"
    assert items[1]["status"] == "open"


def test_a_blocked_bug_with_a_pull_request_does_not_advance(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    queue.add(["MOSIP-60", "MOSIP-61"])
    doc = _doc(tmp_path, "MOSIP-60")
    doc["current_state"] = "WAITING_FOR_USER"
    doc["github"] = {"pull_request": "https://github.com/mosip/example/pull/4"}
    (tmp_path / "MOSIP-60" / "task-manifest.json").write_text(json.dumps(doc), encoding="utf-8")
    parked = queue.advance()
    assert parked.status == "FAIL"
    items = json.loads(queue.queue_path().read_text(encoding="utf-8"))["items"]
    assert items[0]["status"] == "parked" and items[1]["status"] == "open"


def test_queue_note_records_the_commit_the_person_acknowledged(tmp_path, monkeypatch):
    _env(tmp_path, monkeypatch)
    repo = tmp_path / "module"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@example.org",
                    "commit", "-q", "--allow-empty", "-m", "one"], check=True)
    added = queue.add(["MOSIP-70"], repos=[str(repo)])
    assert added.status == "PASS"
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@example.org",
                    "commit", "-q", "--allow-empty", "-m", "two"], check=True)
    warned = queue.status()
    assert any(f.severity == "WARN" and f.rule_id == "QUE-008" for f in warned.findings)
    noted = queue.acknowledge()
    assert noted.status == "PASS"
    quiet = queue.status()
    assert all(f.severity != "WARN" for f in quiet.findings)
