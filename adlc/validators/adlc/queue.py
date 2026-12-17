"""One Jira bug after another. Each bug is its own task and its own pull request.

  python -m adlc queue add --jira <url-or-key> [--jira ...] [--repo <clone>] [--base <ref>] [--fast]
  python -m adlc queue status
  python -m adlc queue next
  python -m adlc queue pr --url <pull-request-url>
  python -m adlc queue note
  python -m adlc queue park [--id <id>] [--reason <text>]
  python -m adlc queue resume [--id <id>]

The list lives in bug-queue.json beside the tasks. `next` and `pr` do not approve commit, push,
or the pull request, and they do not move a workflow state. A blocked bug is parked and the
queue stops. Cursor or Claude plays the current task.

  QUE-001  a list entry is not a Jira key or a /browse/ URL                         BLOCK
  QUE-002  the task could not be created                                            BLOCK
  QUE-003  this bug has no pull request yet; the queue stays here                   INFO
  QUE-004  this bug is blocked; it is parked and the next bug does not start       BLOCK
  QUE-005  the pull request is recorded; the next bug is current                    INFO
  QUE-006  no open bug is left                                                      INFO
  QUE-007  the pull request URL is stored on the task; no approval is granted       INFO
  QUE-008  a later bug reuses the repo note; it does not discover or walk the tree INFO
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import gitio, manifest, records, task, workspace
from .result import BLOCK, INFO, WARN, Result

BLOCKED_OUTCOMES = {"BLOCKED", "ESCALATED", "FAILED"}
BLOCKED_STATES = {"WAITING_FOR_USER", "S_ESCALATE"}
TYPES = {"bug-fix", "bug-fix-fast"}


def queue_path() -> Path:
    root = task.tasks_root()
    parent = root.parent / "bug-queue.json" if root.parent.name == ".adlc-work" else root / "bug-queue.json"
    return parent


def _load() -> dict:
    path = queue_path()
    if not path.is_file():
        return {"base": "", "repo": "", "noted_commit": "", "items": []}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"base": "", "repo": "", "noted_commit": "", "items": []}
    doc.setdefault("items", [])
    doc.setdefault("base", "")
    doc.setdefault("repo", "")
    doc.setdefault("noted_commit", "")
    return doc


def _save(doc: dict) -> None:
    path = queue_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _head(repo: str) -> str:
    if not repo or not Path(repo).is_dir():
        return ""
    try:
        return gitio.git(repo, "rev-parse", "HEAD", check=False).strip()
    except OSError:
        return ""


def _published_context(repo: str) -> Path | None:
    if not repo:
        return None
    path = Path(repo) / ".adlc" / "development" / "local-context.md"
    return path if path.is_file() else None


def _draft_context(repo: str) -> Path | None:
    """Where `adlc discover` writes the note before a person publishes it."""
    if not repo:
        return None
    path = Path(repo) / ".adlc-work" / "onboarding" / ".adlc" / "development" / "local-context.md"
    return path if path.is_file() else None


def _context_file(repo: str) -> Path | None:
    return _published_context(repo) or _draft_context(repo)


def repo_note(repo: str, commit: str, later: bool) -> str:
    """What a bug in this queue is allowed to read before the ticket's own files."""
    published = _published_context(repo) is not None
    draft = _draft_context(repo)
    if published:
        lead = ("Start from `.adlc/development/local-context.md` and this ticket. "
                "Do not run `adlc discover` and do not walk the repository.")
    elif draft is not None:
        lead = (f"Read `{draft.as_posix()}`. Review it and publish it to `.adlc/development/local-context.md`. "
                "Do not run `adlc discover` again and do not walk the repository.")
    elif later:
        lead = ("Discover already ran for an earlier bug. Its draft is "
                "`.adlc-work/onboarding/.adlc/development/local-context.md`. "
                "Publish that file to `.adlc/development/local-context.md`. "
                "Do not run `adlc discover` again and do not walk the repository.")
    else:
        lead = ("`.adlc/development/local-context.md` is missing. Run `adlc discover` once for this repository. "
                "It writes `.adlc-work/onboarding/.adlc/development/local-context.md`. "
                "Review that draft and publish it to `.adlc/development/local-context.md`. "
                "Later bugs reuse the published file and do not discover again.")
    lines = ["## Repo", lead, "Open only the files this Jira names."]
    if repo:
        lines.append(f"Repository: {repo}")
    if commit:
        lines.append(f"Noted at {commit[:12]}. Read the repository again only if HEAD has moved.")
    return "\n".join(lines) + "\n"


def _write_note(task_id: str, repo: str, commit: str, later: bool) -> None:
    _path, _doc = _manifest(task_id)
    if _path is None:
        return
    dest = _path.parent / "packets" / "REPO.md"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(repo_note(repo, commit, later), encoding="utf-8")


def reuse_line(doc: dict) -> tuple[str, str]:
    """(severity, message) for the shared repo note. WARN when HEAD has moved."""
    repo = str(doc.get("repo") or "")
    noted = str(doc.get("noted_commit") or "")
    head = _head(repo)
    if noted and head and head != noted:
        return WARN, (f"shared repo note is for {noted[:12]}; HEAD is {head[:12]}. "
                      "Refresh `.adlc/development/local-context.md`, then run `adlc queue note`.")
    if _published_context(repo):
        where = ".adlc/development/local-context.md"
    elif _draft_context(repo):
        where = ".adlc-work/onboarding/.adlc/development/local-context.md"
    else:
        where = "packets/REPO.md"
    return INFO, f"reuse {where} for this repository; do not discover or walk the tree again"


def parse_jira(text: str) -> tuple[str, str] | None:
    """(key, url). The url is empty when the person passed only a key."""
    raw = (text or "").strip()
    if not raw:
        return None
    found = manifest.JIRA_ITEM_URL.search(raw)
    if found:
        return found.group(1), raw
    key = raw.rstrip("/").rsplit("/", 1)[-1].split("?", 1)[0]
    if manifest.TRACKER_KEY["jira"].match(key):
        return key, raw if raw.startswith("https://") else ""
    return None


def _manifest(task_id: str) -> tuple[Path | None, dict | None]:
    path, doc, _err = task._load(task_id)
    return path, doc


def _pull_request(doc: dict) -> str:
    return str((doc.get("github") or {}).get("pull_request") or "").strip()


def _blocked(doc: dict) -> str:
    if doc.get("outcome") in BLOCKED_OUTCOMES:
        return f"outcome {doc.get('outcome')}"
    if doc.get("current_state") in BLOCKED_STATES:
        return f"state {doc.get('current_state')}"
    for gate in doc.get("gates") or []:
        if str(gate.get("status") or "").upper() in {"FAIL", "FAILED"}:
            return f"gate {gate.get('gate')} {gate.get('status')}"
    return ""


def _current(doc: dict) -> dict | None:
    return next((item for item in doc["items"] if item.get("status") == "current"), None)


def _pin_root(repos: list[str] | None) -> None:
    """Create, look up, and queue the tasks in one directory. An existing ADLC_TASKS wins."""
    if os.environ.get("ADLC_TASKS"):
        return
    repo = next((item for item in (repos or []) if item), "")
    if not repo:
        return
    try:
        top = gitio.git(repo, "rev-parse", "--show-toplevel", check=False).strip()
    except OSError:
        return
    if top:
        os.environ["ADLC_TASKS"] = str(Path(top) / ".adlc-work" / "tasks")


def _activate(task_id: str, res: Result) -> bool:
    activated = task.run("activate", task_id)
    blocked = False
    for finding in activated.findings:
        if finding.severity == BLOCK:
            res.add("QUE-002", BLOCK, finding.message)
            blocked = True
    return activated.status == "PASS" and not blocked


def _link_tracker(key: str, url: str, res: Result) -> bool:
    """Store the parsed key and the original URL. A failed write stops the queue."""
    path, task_doc = _manifest(key)
    if path is None or task_doc is None:
        res.add("QUE-002", BLOCK, f"no task for {key}")
        return False
    tracker = task_doc.get("tracker") or {}
    stored = str(tracker.get("key") or "")
    if stored == key and (tracker.get("url") or not url):
        return True
    task_doc["tracker"] = {"system": "jira", "key": key, "url": url or tracker.get("url") or "",
                           "linked_at": task.now_iso()}
    linked = records._save(str(path), task_doc, Result("queue-tracker"), f"tracker {key}")
    if linked.status != "PASS":
        message = next((f.message for f in linked.findings if f.severity == BLOCK), "tracker write failed")
        res.add("QUE-002", BLOCK, message)
        return False
    return True


def _worktree_hint(doc: dict, item: dict, res: Result) -> str:
    branch = f"bug/{item['id']}"
    base = doc.get("base") or "<upstream/branch>"
    _path, task_doc = _manifest(item["id"])
    approved = bool(task_doc) and any(
        manifest._approval_live(task_doc, approval, "base_branch") for approval in (task_doc.get("approvals") or []))
    if approved and doc.get("base"):
        cut = task.run("worktree", item["id"], base=doc["base"], branch=branch)
        for finding in cut.findings:
            if finding.severity == BLOCK:
                res.add("QUE-002", BLOCK, finding.message)
        if cut.status == "PASS":
            return f" Worktree branch {branch}."
    return (f" After the person approves the base branch: "
            f"adlc task worktree --id {item['id']} --base {base} --branch {branch}.")


def _promote(doc: dict, res: Result) -> Result:
    nxt = next((item for item in doc["items"] if item.get("status") == "open"), None)
    if nxt is None:
        res.add("QUE-006", INFO, "no open bug is left")
        _save(doc)
        return res.finish()
    previous = nxt["status"]
    nxt["status"] = "current"
    nxt["reason"] = ""
    if not _activate(nxt["id"], res):
        nxt["status"] = previous
        _save(doc)
        return res.finish()
    _save(doc)
    hint = _worktree_hint(doc, nxt, res)
    res.add("QUE-005", INFO,
            f"{nxt['id']} is current. Play it in Cursor or Claude: adlc start --id {nxt['id']}.{hint}")
    return res.finish()


def add(jiras: list[str], task_type: str = "bug-fix", fast: bool = False,
        repos: list[str] | None = None, base: str | None = None) -> Result:
    res = Result("queue-add", inputs={"count": len(jiras or [])})
    _pin_root(repos)
    chosen = "bug-fix-fast" if fast else task_type
    if chosen not in TYPES:
        res.add("QUE-001", BLOCK, f"type {chosen} is not a bug task; use bug-fix or bug-fix-fast")
        return res.finish()
    if not jiras:
        res.add("QUE-001", BLOCK, "pass --jira <url-or-key> one or more times")
        return res.finish()
    doc = _load()
    if base:
        doc["base"] = base
    repo = next((item for item in (repos or []) if item), "") or str(doc.get("repo") or "")
    if repo:
        doc["repo"] = repo
        if not doc.get("noted_commit"):
            doc["noted_commit"] = _head(repo)
    commit = str(doc.get("noted_commit") or "")
    for text in jiras:
        parsed = parse_jira(text)
        if parsed is None:
            res.add("QUE-001", BLOCK, f"{text!r} is not a Jira key or a /browse/ URL")
            _save(doc)
            return res.finish()
        key, url = parsed
        if any(item.get("id") == key for item in doc["items"]):
            if not _link_tracker(key, url, res):
                _save(doc)
                return res.finish()
            res.add("QUE-003", INFO, f"{key} is already in the queue")
            continue
        _path, existing = _manifest(key)
        if existing is None:
            created = task.run("new", key, chosen, repos=repos or None)
            if created.status != "PASS":
                message = next((f.message for f in created.findings if f.severity == BLOCK), "task new failed")
                res.add("QUE-002", BLOCK, message)
                _save(doc)
                return res.finish()
        else:
            res.add("QUE-003", INFO, f"{key} already has a task; added to the queue")
        if not _link_tracker(key, url, res):
            _save(doc)
            return res.finish()
        busy = any(item.get("status") in {"current", "parked"} for item in doc["items"])
        status = "open" if busy else "current"
        doc["items"].append({"id": key, "jira": url or key, "key": key, "type": chosen, "status": status, "reason": ""})
        _write_note(key, repo, commit, later=len(doc["items"]) > 1)
        if status == "current" and not _activate(key, res):
            doc["items"][-1]["status"] = "open"
            status = "open"
        res.add("QUE-005", INFO, f"{key} queued as {chosen} ({status})")
    _save(doc)
    return res.finish()


def status() -> Result:
    res = Result("queue-status")
    doc = _load()
    if not doc["items"]:
        res.add("QUE-006", INFO, f"no bugs in {queue_path()}")
        return res.finish()
    for item in doc["items"]:
        res.add("QUE-003", INFO, f"{item.get('status')}: {item.get('id')} {item.get('type')} {item.get('reason') or ''}".rstrip())
    severity, message = reuse_line(doc)
    res.add("QUE-008", severity, message)
    return res.finish()


def advance() -> Result:
    """Move on only when the current bug has a pull request. A block parks it and stops."""
    res = Result("queue-next")
    doc = _load()
    cur = _current(doc)
    if cur is None:
        if any(item.get("status") == "parked" for item in doc["items"]):
            parked = ", ".join(item["id"] for item in doc["items"] if item.get("status") == "parked")
            res.add("QUE-004", BLOCK, f"parked: {parked}. Resume that bug; the queue does not start the next one")
            return res.finish()
        return _promote(doc, res)
    _path, task_doc = _manifest(cur["id"])
    if task_doc is None:
        res.add("QUE-002", BLOCK, f"no task for {cur['id']}")
        return res.finish()
    why = _blocked(task_doc)
    if why:
        cur["status"] = "parked"
        cur["reason"] = why
        _save(doc)
        res.add("QUE-004", BLOCK, f"{cur['id']} is parked ({why}). The next bug does not start")
        return res.finish()
    if not _pull_request(task_doc):
        res.add("QUE-003", INFO,
                f"{cur['id']} is {task_doc.get('current_state')} and has no pull request. The queue stays here")
        severity, message = reuse_line(doc)
        res.add("QUE-008", severity, message)
        return res.finish()
    cur["status"] = "done"
    cur["reason"] = _pull_request(task_doc)
    _save(doc)
    res.add("QUE-007", INFO, f"{cur['id']} pull request recorded; workflow state left at {task_doc.get('current_state')}")
    return _promote(doc, res)


def record_pr(url: str, task_id: str | None = None) -> Result:
    res = Result("queue-pr", inputs={"url": url})
    if not (url or "").startswith("https://") or "/pull/" not in url:
        res.add("QUE-001", BLOCK, "pass --url https://github.com/<org>/<repo>/pull/<n>")
        return res.finish()
    doc = _load()
    cur = _current(doc)
    task_id = task_id or (cur["id"] if cur else "")
    path, task_doc = _manifest(task_id)
    if task_doc is None or path is None:
        res.add("QUE-002", BLOCK, "no current bug: pass --id")
        return res.finish()
    github = task_doc.setdefault("github", {})
    github["pull_request"] = url
    saved = records._save(str(path), task_doc, Result("queue-pr"), f"pull request {url}")
    if saved.status != "PASS":
        for finding in saved.findings:
            if finding.severity == BLOCK:
                res.add(finding.rule_id, BLOCK, finding.message)
        return res.finish()
    res.add("QUE-007", INFO, f"{task_id} pull request stored. No commit, push, or pull-request approval was recorded")
    return res.finish()


def park(task_id: str | None = None, reason: str = "") -> Result:
    res = Result("queue-park")
    doc = _load()
    cur = _current(doc)
    item = next((row for row in doc["items"] if row.get("id") == task_id), None) if task_id else cur
    if item is None:
        res.add("QUE-002", BLOCK, "no current bug to park")
        return res.finish()
    item["status"] = "parked"
    item["reason"] = reason or item.get("reason") or "parked by the person"
    _save(doc)
    res.add("QUE-004", BLOCK, f"{item['id']} is parked. The next bug does not start")
    return res.finish()


def resume(task_id: str | None = None) -> Result:
    res = Result("queue-resume")
    doc = _load()
    item = next((row for row in doc["items"] if row.get("id") == task_id), None) if task_id else next(
        (row for row in doc["items"] if row.get("status") == "parked"), None)
    if item is None or item.get("status") != "parked":
        res.add("QUE-002", BLOCK, "name a parked bug")
        return res.finish()
    for row in doc["items"]:
        if row.get("status") == "current":
            row["status"] = "open"
    item["status"] = "current"
    item["reason"] = ""
    if not _activate(item["id"], res):
        item["status"] = "parked"
        _save(doc)
        return res.finish()
    _save(doc)
    res.add("QUE-005", INFO, f"{item['id']} is current again. adlc start --id {item['id']}")
    return res.finish()


def acknowledge() -> Result:
    """Record that the person refreshed the shared note. Status does not move this commit on its own."""
    res = Result("queue-note")
    doc = _load()
    repo = str(doc.get("repo") or "")
    head = _head(repo)
    if not head:
        res.add("QUE-002", BLOCK, "pass --repo on queue add so the note can name a commit")
        return res.finish()
    doc["noted_commit"] = head
    _save(doc)
    res.add("QUE-008", INFO, f"shared repo note acknowledged at {head[:12]}")
    return res.finish()


def run(action: str, jiras: list[str] | None = None, task_type: str = "bug-fix", fast: bool = False,
        repos: list[str] | None = None, base: str | None = None, pr_url: str | None = None,
        task_id: str | None = None, reason: str = "") -> Result:
    if action == "add":
        return add(jiras or [], task_type, fast, repos, base)
    if action == "status":
        return status()
    if action == "next":
        return advance()
    if action == "note":
        return acknowledge()
    if action == "pr":
        recorded = record_pr(pr_url or "", task_id)
        if recorded.status != "PASS":
            return recorded
        moved = advance()
        moved.findings = recorded.findings + moved.findings
        return moved.finish()
    if action == "park":
        return park(task_id, reason)
    if action == "resume":
        return resume(task_id)
    res = Result("queue")
    res.add("QUE-001", BLOCK, f"unknown queue action {action}")
    return res.finish()
