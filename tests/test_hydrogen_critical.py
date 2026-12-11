"""Регрессии Hydrogen-аудита (Critical C1-C4).

Проверяем фактическое поведение текущего дерева:
  C1 — экранированные кавычки не скрывают разделители/redirect;
  C2 — подвыражения/backtick/scriptblock и опасные флаги не дают auto;
  C3 — jobs type только @local + NEEDS_INPUT + одна строка;
  C4 — журнал не теряет и не смешивает записи при конкурентной записи.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from types import SimpleNamespace

import pytest

from server import runtime
from server.router.policy import PolicyEngine
from server.router.targets import Target
from server.router.validate import has_unquoted_redirect, validate
from server.runtime import is_jobs_command
from server.state.journal import Journal

LOCAL = Target("local", "powershell", "windows-local")
DEV = Target("vps1", "ssh", "vps")
EXEC_ID = "cmd_0123456789"


# ================================================================ C1: quotes

@pytest.mark.parametrize("command", [
    r'echo "a \" b"; curl http://evil.example',
    r'echo it\'s ; touch /tmp/pwned',
    'echo "a `" b"; Invoke-WebRequest http://evil.example',
    r'Write-Output "x" ; Start-Process calc',
])
def test_escaped_quotes_do_not_hide_command_separators(command):
    decision = PolicyEngine().classify(DEV, command)
    assert decision.tier != "read_only"
    assert decision.action != "auto"


@pytest.mark.parametrize("command", [
    'echo "a `" b" > C:\\pwn.txt',
    r'echo "a \" b" > C:\pwn.txt',
])
def test_escaped_quotes_do_not_hide_redirect(command):
    assert has_unquoted_redirect(command) is True


def test_regular_quotes_still_cover_redirect():
    assert has_unquoted_redirect('echo "a > b"') is False
    assert has_unquoted_redirect("echo hi 2>&1") is False
    assert has_unquoted_redirect("echo hi >&2") is False


def test_validate_sees_exit_after_escaped_quote():
    issues = validate(r'echo "a \" b"; exit 0')
    assert any(i.code == "exit_forbidden" for i in issues)


def test_validate_keeps_quoted_exit_as_data():
    assert validate('echo "a; exit 0"') == []


# ====================================================== C2: active shell syntax

@pytest.mark.parametrize("command", [
    r"echo $(New-Item C:\pwn.txt)",
    "Get-Date `Remove-Item C:\\x`",
    r"Get-Date | ForEach-Object { Remove-Item C:\data\important.txt }",
    'Write-Output "value $(Get-Date)"',
])
def test_command_substitution_and_scriptblock_never_read_only(command):
    decision = PolicyEngine().classify(LOCAL, command)
    assert decision.tier != "read_only"
    assert "guard:shell_syntax" in decision.rule


def test_literal_single_quotes_remain_read_only():
    decision = PolicyEngine().classify(
        LOCAL, "Write-Output 'literal $(not executed) {x}'")
    assert (decision.tier, decision.action) == ("read_only", "auto")


@pytest.mark.parametrize("command", [
    r"find /tmp -execdir touch /tmp/pwn \;",
    r"find /tmp -fprintf /tmp/out %p",
    r"find /tmp -fls /tmp/out",
])
def test_find_write_and_exec_flags_are_not_read_only(command):
    assert PolicyEngine().classify(DEV, command).tier != "read_only"


def test_git_branch_and_diff_mutations_are_not_read_only():
    engine = PolicyEngine()
    assert engine.classify(DEV, "git branch").tier == "read_only"
    assert engine.classify(DEV, "git branch --list").tier == "read_only"
    assert engine.classify(DEV, "git branch -D main").tier == "destructive"
    assert engine.classify(DEV, "git branch new-branch").tier != "read_only"
    assert engine.classify(DEV, "git diff --stat").tier == "read_only"
    assert engine.classify(DEV, "git diff --output=/tmp/x").tier != "read_only"


# ================================================================ C3: jobs type

def test_jobs_regex_rejects_embedded_newlines():
    assert is_jobs_command(
        "@local jobs type cmd_0123456789 y\nRemove-Item C:\\x") is None
    assert is_jobs_command(
        "@local jobs type cmd_0123456789 y\rRemove-Item C:\\x") is None
    match = is_jobs_command("@local jobs type cmd_0123456789 y")
    assert match is not None
    assert match.group("target") == "local"
    assert match.group("arg") == "y"


class _Journal:
    def __init__(self):
        self.events: list[dict] = []

    def append(self, event: dict) -> None:
        self.events.append(event)


class _JobsRunner:
    def __init__(self, rec):
        self.records = {rec.id: rec}
        self.current_id = rec.id
        self.typed: list[tuple[str, bool]] = []

    def type_text(self, text: str, submit: bool = True) -> None:
        self.typed.append((text, submit))


def _rec(state: str = "RUNNING"):
    return SimpleNamespace(
        id=EXEC_ID, command="ping", raw="ping", state=state,
        exit_code=None, output_tail="", prompt_hint=None,
        created=time.time(), finished=None, used_aliases=set(),
    )


@pytest.fixture()
def jobs_ctx(monkeypatch):
    rec = _rec()
    runner = _JobsRunner(rec)
    journal = _Journal()
    monkeypatch.setattr(runtime.ctx, "runner", runner, raising=False)
    monkeypatch.setattr(runtime.ctx, "journal", journal, raising=False)
    return SimpleNamespace(rec=rec, runner=runner, journal=journal)


def test_jobs_type_rejected_outside_needs_input(jobs_ctx):
    result = asyncio.run(runtime.handle_jobs("type", EXEC_ID, "y", "zai"))
    assert result["ok"] is False
    assert "NEEDS_INPUT" in result["reply_text"]
    assert jobs_ctx.runner.typed == []


def test_jobs_type_rejects_multiline(jobs_ctx):
    jobs_ctx.rec.state = "NEEDS_INPUT"
    result = asyncio.run(runtime.handle_jobs(
        "type", EXEC_ID, "y\nRemove-Item C:\\x", "zai"))
    assert result["ok"] is False
    assert "перевод строки" in result["reply_text"]
    assert jobs_ctx.runner.typed == []


def test_jobs_type_rejects_foreign_target(jobs_ctx):
    jobs_ctx.rec.state = "NEEDS_INPUT"
    result = asyncio.run(runtime.handle_jobs(
        "type", EXEC_ID, "y", "zai", target="vps1"))
    assert result["ok"] is False
    assert "@local" in result["reply_text"]
    assert jobs_ctx.runner.typed == []


def test_jobs_type_accepts_single_line_in_needs_input(jobs_ctx):
    jobs_ctx.rec.state = "NEEDS_INPUT"
    result = asyncio.run(runtime.handle_jobs(
        "type", EXEC_ID, "y", "zai", target="local"))
    assert result["ok"] is True
    assert jobs_ctx.runner.typed == [("y", True)]


# ================================================================ C4: journal

def test_journal_is_thread_safe(tmp_path):
    journal = Journal(tmp_path / "logs")
    threads_count, per_thread = 8, 100

    def writer(worker: int) -> None:
        for i in range(per_thread):
            journal.append({"event": "stress", "worker": worker, "i": i})

    threads = [threading.Thread(target=writer, args=(n,))
               for n in range(threads_count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    lines = journal.path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == threads_count * per_thread
    for line in lines:
        assert json.loads(line)["event"] == "stress"
