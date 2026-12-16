"""Регрессии доставки результата подтверждённой команды.

/api/approve ждёт 20 секунд. На медленном хосте (WinRM) команда может
завершиться позже: подтверждение возвращает RUNNING, но финальный exec_done
обязан уйти в чат по факту завершения (через on_finish runner'а).
"""
from __future__ import annotations

import asyncio
import time
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from server import runtime
from server.main import app
from server.runtime import BypassState, ctx
from server.state.store import ApprovalStore

BASE = "http://127.0.0.1:8765"
TOKEN = "test-token"
EXT_ID = "hbbmmgjihcejghmceagkdbdmfnaaaoie"
HEADERS = {"X-Bridge-Token": TOKEN}
EXT_HEADERS = {**HEADERS, "origin": f"chrome-extension://{EXT_ID}"}
EXEC_ID = "cmd_5f0a1b2c3d"


class _Vault:
    def resolve(self, text):
        return text, set()

    def mask(self, text, _aliases=None):
        return text

    def mask_output(self, text, _aliases=None):
        return text


class _Session:
    def is_alive(self):
        return True


class _Stats:
    def __init__(self):
        self.records = []

    def record(self, raw, exit_code):
        self.records.append((raw, exit_code))


class _Journal:
    def __init__(self):
        self.events = []

    def append(self, event):
        self.events.append(event)


class _Bus:
    def __init__(self):
        self.events = []

    def publish(self, kind, **data):
        self.events.append({"kind": kind, **data})
        return len(self.events)


class _History:
    def __init__(self):
        self.added = []
        self.finished = []

    def add(self, rec):
        self.added.append(rec)

    def finish_exec(self, rec):
        self.finished.append(rec)


class _SlowRunner:
    """Команда сразу уходит в RUNNING, завершение эмулирует тест."""

    def __init__(self):
        self.records = {}
        self.current_id = None
        self.rec = None
        self.started = []

    def busy(self):
        return self.current_id is not None

    def start(self, command, raw="", used_aliases=None):
        rec = SimpleNamespace(
            id=EXEC_ID, command=command, raw=raw, state="RUNNING",
            exit_code=None, output_tail="still working", prompt_hint=None,
            created=time.time(), finished=None,
            used_aliases=used_aliases or set(),
        )
        self.records[rec.id] = rec
        self.current_id = rec.id
        self.rec = rec
        self.started.append((command, raw))
        return rec.id


def _finish_slow(rec, tail="reply from slow host"):
    rec.state = "DONE"
    rec.exit_code = 0
    rec.output_tail = tail
    rec.finished = time.time()
    runtime.on_exec_finish(rec)


@pytest.fixture()
def slow_env(monkeypatch):
    monkeypatch.setattr(ctx, "cfg", {
        "auth": {"header": "X-Bridge-Token", "token": TOKEN,
                 "extension_id": EXT_ID},
        "output": {"chat_max_chars": 1500, "chat_head_chars": 700,
                   "chat_cmd_chars": 80},
        "server": {"host": "127.0.0.1", "port": 8765},
    }, raising=False)
    monkeypatch.setattr(ctx, "vault", _Vault(), raising=False)
    monkeypatch.setattr(ctx, "session", _Session(), raising=False)
    monkeypatch.setattr(ctx, "stats", _Stats(), raising=False)
    monkeypatch.setattr(ctx, "journal", _Journal(), raising=False)
    monkeypatch.setattr(ctx, "bus", _Bus(), raising=False)
    monkeypatch.setattr(ctx, "history", _History(), raising=False)
    monkeypatch.setattr(ctx, "approvals", ApprovalStore(), raising=False)
    monkeypatch.setattr(ctx, "bypass", BypassState(), raising=False)
    monkeypatch.setattr(ctx, "paused", False, raising=False)
    monkeypatch.setattr(ctx, "exec_adapters", {}, raising=False)
    monkeypatch.setattr(ctx, "exec_done_published", set(), raising=False)
    runner = _SlowRunner()
    monkeypatch.setattr(ctx, "runner", runner, raising=False)
    return SimpleNamespace(
        client=TestClient(app, base_url=BASE),
        store=ctx.approvals, runner=runner, bus=ctx.bus,
        history=ctx.history, journal=ctx.journal,
    )


def _item(target="win_190", action="confirm_id", tier="reversible"):
    return SimpleNamespace(
        target_name=target, rewritten="ping -n 25 127.0.0.1",
        tier=tier, action=action, rule="test",
    )


def test_approve_slow_pushes_exec_done_to_chat_adapter_on_finish(slow_env):
    raw = "@win_190 ping -n 25 127.0.0.1"
    ap = slow_env.store.add(raw, _item())
    ap.meta["adapter"] = "qwen"

    r = slow_env.client.post(
        "/api/approve",
        json={"id": ap.id, "typed": ap.code, "wait_seconds": 0},
        headers=HEADERS,
    )

    assert r.status_code == 200, r.text
    assert r.json()["state"] == "RUNNING"
    assert r.json()["id"] == EXEC_ID
    assert [e for e in slow_env.bus.events if e["kind"] == "exec_done"] == []
    assert runtime.ctx.exec_adapters[EXEC_ID]["adapter"] == "qwen"

    rec = slow_env.runner.rec
    _finish_slow(rec)

    done = [e for e in slow_env.bus.events if e["kind"] == "exec_done"]
    assert len(done) == 1
    ev = done[0]
    assert ev["source"] == "approve"
    assert ev["adapter"] == "qwen"
    assert ev["target"] == "win_190"
    assert ev["raw"] == raw
    assert ev["state"] == "DONE"
    assert ev["exit_code"] == 0
    assert "exit 0" in ev["reply_text"]
    assert "reply from slow host" in ev["reply_text"]
    assert slow_env.history.finished == [rec]
    assert EXEC_ID not in runtime.ctx.exec_adapters

    # Повторный/параллельный источник (jobs status) не дублирует exec_done.
    res = asyncio.run(runtime.handle_jobs("status", EXEC_ID, "", "qwen"))
    assert res["ok"] is True
    assert len([e for e in slow_env.bus.events if e["kind"] == "exec_done"]) == 1


def test_ext_exec_slow_bypass_pushes_exec_done_on_finish(slow_env, monkeypatch):
    class _Pipeline:
        def plan(self, raw):
            return SimpleNamespace(
                items=[_item()], issues=[],
                command="ping -n 25 127.0.0.1", raw=raw,
            )

    monkeypatch.setattr(ctx, "pipeline", _Pipeline(), raising=False)
    monkeypatch.setattr(
        ctx, "registry",
        SimpleNamespace(lookup=lambda _name: SimpleNamespace(tags=())),
        raising=False,
    )
    ctx.bypass.on("soft", False)

    raw = "@win_190 ping -n 25 127.0.0.1"
    r = slow_env.client.post("/ext/exec", json={
        "raw": raw, "msg_hash": uuid.uuid4().hex, "url": "",
        "adapter": "qwen", "wait_seconds": 0,
    }, headers=EXT_HEADERS)

    assert r.status_code == 200, r.text
    data = r.json()
    assert data["ok"] is True and data["executed"] is True
    assert data["exec_id"] == EXEC_ID
    assert [e for e in slow_env.bus.events if e["kind"] == "exec_done"] == []
    assert runtime.ctx.exec_adapters[EXEC_ID]["adapter"] == "qwen"

    _finish_slow(slow_env.runner.rec, tail="bypass slow output")

    done = [e for e in slow_env.bus.events if e["kind"] == "exec_done"]
    assert len(done) == 1
    ev = done[0]
    assert ev["source"] == "ext"
    assert ev["adapter"] == "qwen"
    assert ev["target"] == "win_190"
    assert "bypass slow output" in ev["reply_text"]


def test_approve_fast_terminal_publishes_once_and_finish_is_noop(slow_env):
    raw = "@win_190 ping -n 25 127.0.0.1"
    ap = slow_env.store.add(raw, _item())
    ap.meta["adapter"] = "qwen"

    # Эмулируем завершение до возврата execute: при wait_seconds=0 execute
    # вернёт уже DONE, а on_finish затем не должен продублировать событие.
    orig_start = slow_env.runner.start

    def start_done(command, raw="", used_aliases=None):
        exec_id = orig_start(command, raw=raw, used_aliases=used_aliases)
        rec = slow_env.runner.rec
        rec.state = "DONE"
        rec.exit_code = 0
        rec.output_tail = "fast output"
        rec.finished = time.time()
        return exec_id

    slow_env.runner.start = start_done

    r = slow_env.client.post(
        "/api/approve",
        json={"id": ap.id, "typed": ap.code, "wait_seconds": 0},
        headers=HEADERS,
    )

    assert r.status_code == 200, r.text
    assert r.json()["state"] == "DONE"
    assert len([e for e in slow_env.bus.events if e["kind"] == "exec_done"]) == 1

    runtime.on_exec_finish(slow_env.runner.rec)

    assert len([e for e in slow_env.bus.events if e["kind"] == "exec_done"]) == 1
