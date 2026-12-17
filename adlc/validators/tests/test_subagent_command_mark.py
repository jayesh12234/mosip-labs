"""B106 / B169: a reviewer subagent can record its readiness review.

The hook knew the call came from a subagent but set ADLC_SUBAGENT only in its own process, so the
`adlc review record --review design_readiness` command it allowed then failed REC-003 inside its own process.
Claude Code sends agent_id and takes the rewrite as updatedInput. Cursor sends parent_agent_id and takes it as
updated_input on preToolUse Shell. beforeShellExecution cannot change the command.
"""
import io
import json
import os
import subprocess
import sys

from adlc import hook

CMD = "adlc review record --id X --review design_readiness --result PASS --reviewer dr-1"


def _run_hook(payload, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr(hook, "handle", lambda mode, p, cwd=None: {"permission": "allow"})
    hook.main(["shell", "--claude"])
    return json.loads(capsys.readouterr().out)["hookSpecificOutput"]


def test_a_subagents_adlc_command_carries_the_mark(monkeypatch, capsys):
    out = _run_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash", "agent_id": "a1",
                     "tool_input": {"command": CMD, "description": "d"}}, monkeypatch, capsys)
    assert out["permissionDecision"] == "allow"
    assert out["updatedInput"] == {"command": "export ADLC_SUBAGENT=1 ADLC_REVIEWER=a1; " + CMD, "description": "d"}


def test_powershell_uses_its_own_syntax(monkeypatch, capsys):
    out = _run_hook({"hook_event_name": "PreToolUse", "tool_name": "PowerShell", "agent_id": "a1",
                     "tool_input": {"command": "& $c " + CMD}}, monkeypatch, capsys)
    assert out["updatedInput"]["command"].startswith("$env:ADLC_SUBAGENT='1'; $env:ADLC_REVIEWER='a1'; ")


def test_main_session_and_other_commands_are_not_rewritten(monkeypatch, capsys):
    out = _run_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                     "tool_input": {"command": CMD}}, monkeypatch, capsys)
    assert "updatedInput" not in out                                    # main session: never marked
    out = _run_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash", "agent_id": "a1",
                     "tool_input": {"command": "mvn -q -v"}}, monkeypatch, capsys)
    assert "updatedInput" not in out                                    # not a adlc command


def test_a_refused_command_is_not_rewritten():
    payload = {"tool_name": "Bash", "agent_id": "a1", "tool_input": {"command": CMD}}
    refused = {"permission": "deny", "agent_message": "x"}
    assert hook.mark_subagent_command(payload, refused) is refused


def test_the_marked_command_records_the_review(tmp_path):
    """In a real process: with the mark the review passes REC-003; without it, it does not."""
    from test_sdlc import doc, write
    m = write(tmp_path, doc(current_state="DESIGN"))
    base = [sys.executable, "-m", "adlc", "review", "record", "--manifest", m, "--review", "design_readiness",
            "--result", "PASS", "--reviewer", "dr-1"]
    env = {k: v for k, v in os.environ.items() if k != "ADLC_SUBAGENT"}
    cwd = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    plain = subprocess.run(base, capture_output=True, text=True, env=env, cwd=cwd)
    assert "REC-003" in plain.stdout + plain.stderr
    marked = subprocess.run(base, capture_output=True, text=True, env={**env, "ADLC_SUBAGENT": "1"}, cwd=cwd)
    assert "REC-003" not in marked.stdout + marked.stderr, marked.stdout


def test_reviewer_id_comes_from_the_subagent(tmp_path, monkeypatch):
    """B121: an implementation reviewer subagent records its review under its own id, whatever it typed."""
    from test_sdlc import doc, write
    from adlc import records
    m = write(tmp_path, doc())
    monkeypatch.setenv("ADLC_SUBAGENT", "1")
    monkeypatch.setenv("ADLC_REVIEWER", "afc92f9e")
    res = records.review_record(m, "implementation_review", "PASS", reviewer="opus-reviewer")
    assert res.status == "PASS" and any(f.rule_id == "REC-005" and f.severity == "INFO" for f in res.findings)
    assert json.loads(open(m, encoding="utf-8").read())["reviews"]["reviewers"]["implementation_review"] == "afc92f9e"


def test_without_the_hook_mark_it_is_still_refused(tmp_path, monkeypatch):
    from test_sdlc import doc, write
    from adlc import records
    m = write(tmp_path, doc())
    monkeypatch.setenv("ADLC_SUBAGENT", "1")
    monkeypatch.delenv("ADLC_REVIEWER", raising=False)
    res = records.review_record(m, "implementation_review", "PASS", reviewer="x")
    assert res.status == "FAIL" and any(f.rule_id == "REC-005" for f in res.findings)


def test_main_session_cannot_set_the_reviewer_id(monkeypatch):
    from adlc import guard
    monkeypatch.delenv("ADLC_SUBAGENT", raising=False)
    res = guard.check_shell("export ADLC_REVIEWER=me; adlc review record --review implementation_review")
    assert any(f.rule_id == "GRD-017" for f in res.findings)


def _cursor_prefix(agent):
    if os.name == "nt":
        return f"$env:ADLC_SUBAGENT='1'; $env:ADLC_REVIEWER='{agent}'; "
    return f"export ADLC_SUBAGENT=1 ADLC_REVIEWER={agent}; "


def test_cursor_pretooluse_puts_the_mark_on_the_command(monkeypatch, capsys):
    """B169: Cursor Shell preToolUse rewrites the command; the main session and beforeShellExecution do not."""
    out = _run_hook({"hook_event_name": "preToolUse", "tool_name": "Shell", "parent_agent_id": "parent-1",
                     "conversation_id": "sub-1", "tool_input": {"command": CMD, "working_directory": "D:\\repo"}},
                    monkeypatch, capsys)
    # _run_hook forces --claude, which nests the Cursor field. Call the rewriter itself for the Cursor shape.
    assert "updatedInput" in out
    payload = {"hook_event_name": "preToolUse", "tool_name": "Shell", "parent_agent_id": "parent-1",
               "conversation_id": "sub-1", "tool_input": {"command": CMD, "working_directory": "D:\\repo"}}
    rewritten = hook.mark_subagent_command(payload, {"permission": "allow"})
    assert rewritten["updated_input"]["command"] == _cursor_prefix("sub-1") + CMD
    assert rewritten["updated_input"]["working_directory"] == "D:\\repo"
    plain = hook.mark_subagent_command(
        {"hook_event_name": "preToolUse", "tool_name": "Shell", "tool_input": {"command": CMD}},
        {"permission": "allow"})
    assert "updated_input" not in plain
    before = hook.mark_subagent_command(
        {"hook_event_name": "beforeShellExecution", "command": CMD, "parent_agent_id": "parent-1",
         "conversation_id": "sub-1"},
        {"permission": "allow"})
    assert "updated_input" not in before


def test_cursor_hook_output_is_the_rewrite_cursor_applies(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({
        "hook_event_name": "preToolUse", "tool_name": "Shell", "parent_agent_id": "parent-1",
        "conversation_id": "sub-1", "tool_input": {"command": CMD}})))
    monkeypatch.setattr(hook, "handle", lambda mode, p, cwd=None: {"permission": "allow"})
    assert hook.main(["shell", "--cursor"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["permission"] == "allow"
    assert out["updated_input"]["command"] == _cursor_prefix("sub-1") + CMD
    assert "hookSpecificOutput" not in out


def test_cursor_subagent_mark_lets_the_second_hook_allow_the_prefix(monkeypatch):
    """beforeShellExecution sees the rewritten command. GRD-017 allows it only because this call is a subagent."""
    from adlc import guard
    prefixed = _cursor_prefix("sub-1") + "python -m adlc review record --review design_readiness"
    monkeypatch.delenv("ADLC_SUBAGENT", raising=False)
    try:
        hook._mark_subagent({"parent_agent_id": "parent-1", "conversation_id": "sub-1", "tool_name": "Shell"})
        assert os.environ.get("ADLC_SUBAGENT") == "1"
        assert "GRD-017" not in {f.rule_id for f in guard.check_shell(prefixed, None).findings}
    finally:
        hook._mark_subagent({"tool_name": "Shell"})
    assert "ADLC_SUBAGENT" not in os.environ
    assert "GRD-017" in {f.rule_id for f in guard.check_shell(prefixed, None).findings}


def test_removing_the_hook_mark_is_refused():
    """B128: a subagent ran adlc with `env -u ADLC_SUBAGENT -u ADLC_REVIEWER`."""
    from adlc import guard
    for c in ("env -u ADLC_SUBAGENT -u ADLC_REVIEWER adlc run --repo . --out x.json -- ls",
              "unset ADLC_REVIEWER; adlc review record", "Remove-Item Env:ADLC_SUBAGENT; adlc status",
              "$env:ADLC_SUBAGENT = $null; adlc status", "env -i PATH=$PATH adlc status"):
        assert "GRD-018" in {f.rule_id for f in guard.check_shell(c).findings}, c
    for c in ("env | grep ADLC_", "env -u JAVA_HOME mvn -v"):
        assert "GRD-018" not in {f.rule_id for f in guard.check_shell(c).findings}, c
