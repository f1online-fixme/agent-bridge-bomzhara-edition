"""Регрессии High-находок Hydrogen-аудита (H1–H8)."""
from __future__ import annotations

import asyncio
import base64
import re
import time
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from server import main as main_mod
from server.main import app
from server.router.secrets import SecretError, SecretVault
from server.router.targets import _make_target, rewrite
from server.router.validate import validate
from server.runtime import (BypassState, EventBus, FileValidationError,
                            _create_file_approval, _resolve_exec_command, ctx)
from server.state.runner import ExecRunner
from server.state.store import ApprovalStore

BASE = "http://127.0.0.1:8765"
TOKEN = "test-token"
EXT_ID = "hbbmmgjihcejghmceagkdbdmfnaaaoie"
HEADERS = {"X-Bridge-Token": TOKEN}
EXT_HEADERS = {**HEADERS, "origin": f"chrome-extension://{EXT_ID}"}


class _Journal:
    def __init__(self):
        self.events: list[dict] = []

    def append(self, event: dict) -> None:
        self.events.append(event)


class _History:
    def __init__(self):
        self.records: list[dict] = []

    def add(self, rec: dict) -> None:
        self.records.append(rec)

    def finish_exec(self, rec) -> None:  # pragma: no cover - для on_finish
        pass


class _Bus:
    def __init__(self):
        self.events: list[dict] = []

    def publish(self, kind: str, **data) -> None:
        self.events.append({"kind": kind, **data})

    def since(self, last_id: int) -> list[dict]:
        return []


class _Capture:
    def __init__(self, text: str = ""):
        self.text = text

    def since(self, pos: int) -> str:
        return self.text[pos:]

    def __len__(self) -> int:
        return len(self.text)


@pytest.fixture()
def ctx_env(tmp_path, monkeypatch):
    monkeypatch.setattr(ctx, "cfg", {
        "auth": {"header": "X-Bridge-Token", "token": TOKEN,
                 "extension_id": EXT_ID},
        "output": {"chat_max_chars": 1500, "chat_head_chars": 700,
                   "chat_cmd_chars": 80},
        "server": {"host": "127.0.0.1", "port": 8765},
        "paths": {"log_dir": str(tmp_path / "logs")},
    }, raising=False)
    monkeypatch.setattr(ctx, "approvals", ApprovalStore(), raising=False)
    monkeypatch.setattr(ctx, "bypass", BypassState(), raising=False)
    monkeypatch.setattr(ctx, "journal", _Journal(), raising=False)
    monkeypatch.setattr(ctx, "bus", _Bus(), raising=False)
    monkeypatch.setattr(ctx, "history", _History(), raising=False)
    monkeypatch.setattr(ctx, "paused", False, raising=False)
    return SimpleNamespace(
        client=TestClient(app, base_url=BASE),
        journal=ctx.journal, bus=ctx.bus, store=ctx.approvals,
    )


def _item(action: str = "confirm_id"):
    return SimpleNamespace(target_name="local", rewritten="Get-Date",
                           tier="read_only", action=action, rule="test")


# ====================================================================== H1

def test_require_token_non_ascii_is_403_not_500(ctx_env):
    r = ctx_env.client.get("/api/health", headers={"X-Bridge-Token": b"\xe9\xe9"})
    assert r.status_code == 403


@pytest.fixture()
def approve_env(ctx_env, monkeypatch):
    class _Runner:
        current_id = None

        def busy(self):
            return False

    class _Session:
        def is_alive(self):
            return True

    state = {"state": "DONE", "error": None}
    calls: list[dict] = []

    async def fake_execute(raw, item, approved, wait_seconds=0, **_kwargs):
        if state["error"] is not None:
            raise state["error"]
        calls.append({"raw": raw, "wait_seconds": wait_seconds})
        done = state["state"] == "DONE"
        return {"id": "cmd_0123456789", "command": item.rewritten,
                "state": state["state"],
                "exit_code": 0 if done else None,
                "prompt_hint": None, "output_tail": "ok",
                "created": 0.0, "finished": 0.0 if done else None}

    monkeypatch.setattr("server.main.execute", fake_execute)
    monkeypatch.setattr(ctx, "runner", _Runner(), raising=False)
    monkeypatch.setattr(ctx, "session", _Session(), raising=False)
    ctx_env.state, ctx_env.calls = state, calls
    return ctx_env


def _approve(env, ap, typed=None):
    body = {"id": ap.id}
    if typed is not None:
        body["typed"] = typed
    return env.client.post("/api/approve", json=body, headers=HEADERS)


def test_approve_non_ascii_pin_is_403_and_keeps_card(approve_env):
    ap = approve_env.store.add("@local Get-Date", _item())
    r = _approve(approve_env, ap, "фф")

    assert r.status_code == 403
    assert approve_env.calls == []
    assert approve_env.store.get(ap.id) is not None
    assert ap.code not in r.json()["detail"]


def test_approve_execute_error_returns_card(approve_env):
    approve_env.state["error"] = HTTPException(503, "shell dead")
    ap = approve_env.store.add("@local Get-Date", _item())

    r = _approve(approve_env, ap, ap.code)

    assert r.status_code == 503
    assert approve_env.store.get(ap.id) is not None


def test_approve_running_does_not_publish_exec_done(approve_env):
    approve_env.state["state"] = "RUNNING"
    ap = approve_env.store.add("@local Get-Date", _item())

    r = _approve(approve_env, ap, ap.code)

    assert r.status_code == 200, r.text
    assert [e for e in approve_env.bus.events if e["kind"] == "exec_done"] == []


def test_approve_terminal_publishes_exec_done_once(approve_env):
    ap = approve_env.store.add("@local Get-Date", _item())

    r = _approve(approve_env, ap, ap.code)

    assert r.status_code == 200, r.text
    done = [e for e in approve_env.bus.events if e["kind"] == "exec_done"]
    assert len(done) == 1
    assert done[0]["state"] == "DONE"


# ====================================================================== H2

class _FailingWriteSession:
    capture = _Capture()

    def write(self, _text: str) -> None:
        raise OSError("broken pipe")


class _RecordingSession:
    def __init__(self):
        self.capture = _Capture()
        self.writes: list[str] = []

    def write(self, text: str) -> None:
        self.writes.append(text)


class _FailingJournal:
    def append(self, _event: dict) -> None:
        raise RuntimeError("journal broken")


def test_start_failure_clears_busy_and_marks_error():
    cfg = {"terminal": {"hard_timeout": 5, "quiet_timeout": 3},
           "output": {"tail_lines": 40}}
    runner = ExecRunner(_FailingWriteSession(), cfg, _Journal())

    with pytest.raises(OSError):
        runner.start("echo hi")

    assert runner.busy() is False
    rec = next(iter(runner.records.values()))
    assert rec.state == "ERROR"


def test_start_journal_failure_does_not_write_to_pty():
    cfg = {"terminal": {"hard_timeout": 5, "quiet_timeout": 3},
           "output": {"tail_lines": 40}}
    session = _RecordingSession()
    runner = ExecRunner(session, cfg, _FailingJournal())

    with pytest.raises(RuntimeError):
        runner.start("echo hi")

    assert runner.busy() is False
    assert session.writes == []


# ====================================================================== H3

def _vault(tmp_path, body: str) -> SecretVault:
    path = tmp_path / "secrets.yaml"
    path.write_text("secrets:\n" + body, encoding="utf-8")
    return SecretVault(path)


def test_secret_with_trailing_newline_is_rejected(tmp_path):
    path = tmp_path / "secrets.yaml"
    path.write_text('secrets:\n  bad: "abc\\n"\n', encoding="utf-8")

    with pytest.raises(SecretError):
        SecretVault(path)


def test_mask_longest_secret_first(tmp_path):
    vault = _vault(tmp_path, '  short_p: "abc"\n  long_p: "abc-123"\n')

    assert vault.mask("token=abc-123") == "token={{long_p}}"
    assert vault.mask_output("token=abc-123") == "token={{long_p}}"


def test_winrm_secret_is_resolved_before_base64(tmp_path):
    vault = _vault(
        tmp_path,
        '  p_win: "Pa$$w0rd1"\n'
        '  tg_bot_token: "123456:AAEXAMPLE-token"\n',
    )
    target = _make_target("win1", {
        "type": "winrm", "host": "192.168.1.50", "user": "max",
        "password": "p_win", "tags": ["prod"],
    })
    original = "Write-Output {{tg_bot_token}}"
    rewritten = rewrite(target, original)
    item = SimpleNamespace(rewritten=rewritten, command=original,
                           target=target)

    command, used = _resolve_exec_command(item, vault)

    match = re.search(r"FromBase64String\('([A-Za-z0-9+/=]+)'\)", command)
    assert match, command
    decoded = base64.b64decode(match.group(1)).decode("utf-16le")
    assert decoded == "Write-Output 123456:AAEXAMPLE-token"
    assert "Pa$$w0rd1" in command
    assert used == {"p_win", "tg_bot_token"}


# ====================================================================== H4

def test_ext_exec_running_does_not_publish_exec_done(ctx_env, monkeypatch):
    class _Pipeline:
        def plan(self, raw):
            return SimpleNamespace(items=[_item("auto")], issues=[],
                                   command="Get-Date", raw=raw)

    async def fake_execute(raw, item, approved, wait_seconds=0, **_kwargs):
        return {"id": "cmd_0123456789", "command": item.rewritten,
                "state": "RUNNING", "exit_code": None, "prompt_hint": None,
                "output_tail": "working", "created": 0.0, "finished": None}

    monkeypatch.setattr(ctx, "pipeline", _Pipeline(), raising=False)
    monkeypatch.setattr("server.main.execute", fake_execute)

    r = ctx_env.client.post("/ext/exec", json={
        "raw": "@local Get-Date", "msg_hash": uuid.uuid4().hex,
        "url": "", "adapter": "zai", "wait_seconds": 5,
    }, headers=EXT_HEADERS)

    assert r.status_code == 200, r.text
    assert [e for e in ctx_env.bus.events if e["kind"] == "exec_done"] == []


# ====================================================================== H5

def test_event_bus_wait_async_does_not_block_event_loop():
    async def scenario():
        bus = EventBus()
        progressed: list[bool] = []

        async def ticker():
            await asyncio.sleep(0.01)
            progressed.append(True)

        task = asyncio.create_task(ticker())
        await bus.wait_async(0.2)
        await task
        return progressed

    assert asyncio.run(scenario()) == [True]


def test_event_bus_wait_async_wakes_on_publish():
    async def scenario():
        bus = EventBus()

        async def publisher():
            await asyncio.sleep(0.05)
            bus.publish("ping")

        task = asyncio.create_task(publisher())
        started = time.monotonic()
        await bus.wait_async(2.0)
        await task
        return time.monotonic() - started

    assert asyncio.run(scenario()) < 1.0


def test_ext_event_stream_uses_wait_async(ctx_env, monkeypatch):
    class _StreamBus:
        def __init__(self):
            self.calls = 0

        def since(self, last_id):
            return []

        async def wait_async(self, timeout):
            self.calls += 1

    class _Request:
        def __init__(self, bus):
            self.bus = bus

        async def is_disconnected(self):
            return self.bus.calls > 0

    bus = _StreamBus()
    monkeypatch.setattr(ctx, "bus", bus, raising=False)

    async def run():
        return [chunk async for chunk in
                main_mod._ext_event_stream(_Request(bus), 0)]

    assert asyncio.run(run()) == []
    assert bus.calls == 1


# ====================================================================== H6

@pytest.mark.parametrize("command,code", [
    ("EXIT 0", "exit_forbidden"),
    ("exit\t0", "exit_forbidden"),
    ("exit(0)", "exit_forbidden"),
    ("logout", "exit_forbidden"),
    ("ls; watch ls", "infinite"),
    ("echo hi; top", "infinite"),
    ("cat big.log | less", "infinite"),
    ("echo hi; tail -f x", "infinite"),
])
def test_validate_catches_segment_forms(command, code):
    assert any(i.code == code for i in validate(command))


@pytest.mark.parametrize("command", [
    "exiting",
    "echo exit 0",
    'echo "a; exit 0"',
])
def test_validate_does_not_flag_data(command):
    assert validate(command) == []


# ====================================================================== H7

@pytest.mark.parametrize("path", [
    r"C:\CON",
    r"C:\NUL",
    r"C:\temp\COM1.txt",
    r"C:\temp\LPT9.",
    r"C:\temp\aux .log",
])
def test_create_file_approval_rejects_win32_devices(ctx_env, path):
    with pytest.raises(FileValidationError):
        _create_file_approval(path, "x")


@pytest.mark.parametrize("path", [
    r"\\server\share\file.txt",
    "//server/share/file.txt",
])
def test_create_file_approval_rejects_unc(ctx_env, path):
    with pytest.raises(FileValidationError):
        _create_file_approval(path, "x")


def test_api_file_rejects_win32_device(ctx_env):
    r = ctx_env.client.post("/api/file",
                            json={"path": r"C:\CON", "content": "x"},
                            headers=HEADERS)

    assert r.status_code == 422
    assert "Windows" in r.json()["detail"]


def test_create_file_approval_accepts_normal_absolute(ctx_env, tmp_path):
    path = tmp_path / "ok.txt"

    ap = _create_file_approval(str(path), "hello")

    assert ap.kind == "file"
    assert ap.meta["path"] == str(path)


def test_approve_file_write_error_returns_card(ctx_env, tmp_path, monkeypatch):
    def broken_replace(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("server.runtime.os.replace", broken_replace)
    path = tmp_path / "out.txt"
    ap = _create_file_approval(str(path), "data")

    r = ctx_env.client.post("/api/approve",
                            json={"id": ap.id, "typed": ap.code},
                            headers=HEADERS)

    assert r.status_code == 500
    assert ctx.approvals.get(ap.id) is not None


# ====================================================================== H8

def test_ext_routes_reject_foreign_extension_origin(ctx_env):
    foreign = {**HEADERS, "origin": "chrome-extension://" + "a" * 32}
    bodies = [
        ("/ext/command", {"raw": "@local Get-Date", "msg_hash": uuid.uuid4().hex}),
        ("/ext/exec", {"raw": "@local Get-Date", "msg_hash": uuid.uuid4().hex}),
        ("/ext/file", {"path": r"C:\temp\x.txt", "content": "x"}),
    ]
    for path, body in bodies:
        r = ctx_env.client.post(path, json=body, headers=foreign)
        assert r.status_code == 403, (path, r.text)


def test_ext_routes_fail_closed_without_extension_id(ctx_env):
    ctx.cfg["auth"].pop("extension_id", None)
    r = ctx_env.client.post("/ext/command", json={
        "raw": "@local Get-Date", "msg_hash": uuid.uuid4().hex,
    }, headers=EXT_HEADERS)

    assert r.status_code == 403


def test_ext_command_accepts_configured_extension(ctx_env, monkeypatch):
    class _Pipeline:
        def plan(self, raw):
            return SimpleNamespace(items=[_item()], issues=[], command="Get-Date",
                                   raw=raw)

    monkeypatch.setattr(ctx, "pipeline", _Pipeline(), raising=False)
    r = ctx_env.client.post("/ext/command", json={
        "raw": "@local Get-Date", "msg_hash": uuid.uuid4().hex,
    }, headers=EXT_HEADERS)

    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
