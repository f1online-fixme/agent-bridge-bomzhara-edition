"""Регрессии для длительного цикла `jobs wait`.

Сервер умеет ждать повторно (до 60 с за вызов, без общего лимита).
Расширение не должно отбрасывать новое DOM-сообщение с тем же текстом
`jobs wait cmd_xxx` гардом `lastHash`.
"""
from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from server import runtime


ROOT = Path(__file__).resolve().parents[1]
CONTENT_JS = ROOT / "extension" / "content.js"
EXEC_ID = "cmd_abcdef1234"


class _Bus:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def publish(self, kind: str, **data) -> int:
        self.events.append({"kind": kind, **data})
        return len(self.events)


class _Journal:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def append(self, event: dict) -> None:
        self.events.append(event)


class _Vault:
    def mask(self, text: str, _aliases=None) -> str:
        return text


@pytest.fixture()
def jobs_ctx(monkeypatch):
    rec = SimpleNamespace(
        id=EXEC_ID,
        command="ping -n 100 127.0.0.1",
        raw="ping -n 100 127.0.0.1",
        state="RUNNING",
        exit_code=None,
        output_tail="Reply from 127.0.0.1...",
        prompt_hint=None,
        created=time.time(),
        finished=None,
        used_aliases=set(),
    )
    runner = SimpleNamespace(records={EXEC_ID: rec}, current_id=EXEC_ID)
    bus = _Bus()
    journal = _Journal()

    monkeypatch.setattr(runtime.ctx, "cfg", {
        "output": {"chat_max_chars": 1500, "chat_head_chars": 700, "chat_cmd_chars": 80},
    }, raising=False)
    monkeypatch.setattr(runtime.ctx, "vault", _Vault(), raising=False)
    monkeypatch.setattr(runtime.ctx, "runner", runner, raising=False)
    monkeypatch.setattr(runtime.ctx, "bus", bus, raising=False)
    monkeypatch.setattr(runtime.ctx, "journal", journal, raising=False)
    monkeypatch.setattr(runtime.ctx, "exec_done_published", set(), raising=False)

    async def fast_wait(_runner, _exec_id, _seconds):
        return _runner.records[_exec_id]

    monkeypatch.setattr(runtime, "_wait_terminal", fast_wait)
    return SimpleNamespace(rec=rec, runner=runner, bus=bus, journal=journal)


def test_repeated_jobs_wait_returns_reply_each_time(jobs_ctx):
    """Три одинаковых `jobs wait` подряд не должны упираться в лимит."""
    for _ in range(3):
        res = asyncio.run(runtime.handle_jobs("wait", EXEC_ID, "60", "deepseek"))
        assert res["ok"] is True
        assert res["exec_id"] == EXEC_ID
        assert res["state"] == "RUNNING"
        assert "RUNNING" in res["reply_text"]

    waits = [e for e in jobs_ctx.journal.events if e["event"] == "jobs_wait"]
    assert len(waits) == 3
    assert all(e["state"] == "RUNNING" for e in waits)
    assert all(e["exec_done_published"] is False for e in waits)


def test_jobs_wait_after_completion_returns_terminal_reply(jobs_ctx):
    jobs_ctx.rec.state = "DONE"
    jobs_ctx.rec.exit_code = 0
    jobs_ctx.rec.output_tail = "done"

    first = asyncio.run(runtime.handle_jobs("wait", EXEC_ID, "60", "deepseek"))
    second = asyncio.run(runtime.handle_jobs("wait", EXEC_ID, "60", "deepseek"))

    assert first["ok"] is second["ok"] is True
    assert "exit 0" in first["reply_text"]
    assert "exit 0" in second["reply_text"]
    # Финальный push публикуется ровно один раз, но ответ на повторный
    # `jobs wait` всё равно возвращается.
    assert len([e for e in jobs_ctx.bus.events if e["kind"] == "exec_done"]) == 1
    assert jobs_ctx.rec.id in runtime.ctx.exec_done_published


def test_content_polling_does_not_block_jobs_by_last_hash():
    """Новое сообщение с тем же телом jobs-команды должно уходить на сервер.

    Регрессия v17.5: hash считался по телу команды, и повторный
    `jobs wait cmd_xxx` отбрасывался до проверки isJobsCommand.
    """
    src = CONTENT_JS.read_text(encoding="utf-8")
    start = src.index("const jobs = isJobsCommand(body);")
    end = src.index("dispatchCmd(body, h);", start)
    decision = src[start:end]

    branch = re.search(
        r"if\s*\(jobs\)\s*\{(?P<jobs>.*?)\}\s*else\s*\{(?P<other>.*?)\}",
        decision,
        re.S,
    )
    assert branch, "в polling-цикле content.js нет ветки if (jobs) / else"

    jobs_branch = branch.group("jobs")
    other_branch = branch.group("other")
    assert "sameMsg" in jobs_branch, "jobs-ветка должна защищаться от повтора sameMsg"
    assert "lastHash" not in jobs_branch, "jobs-ветка не должна зависеть от lastHash"
    assert "lastHash" in other_branch, "для обычных команд гард lastHash должен остаться"
