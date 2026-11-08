"""Kill-switch: при paused=true новые пути исполнения должны быть закрыты.

Регрессии:
- /api/type писал в PTY в обход paused;
- /api/edit исполнял auto-команду без paused-check;
- execute() не проверял paused (защита для будущих вызывающих);
- AllQueue продолжал @all-серию после kill.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from server.main import app
from server.runtime import AllQueue, ctx, execute
from server.state.store import ApprovalStore

BASE = "http://127.0.0.1:8765"
TOKEN = "test-token"
EXT_ID = "hbbmmgjihcejghmceagkdbdmfnaaaoie"
HEADERS = {"X-Bridge-Token": TOKEN}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(ctx, "cfg", {
        "auth": {"header": "X-Bridge-Token", "token": TOKEN,
                 "extension_id": EXT_ID},
    })
    return TestClient(app, base_url=BASE)


class RecordingRunner:
    def __init__(self):
        self.typed: list[tuple[str, bool]] = []
        self.started: list[str] = []

    def type_text(self, text: str, submit: bool = True) -> None:
        self.typed.append((text, submit))

    def busy(self) -> bool:
        return False

    def start(self, command: str, raw: str = "", used_aliases=None) -> str:
        self.started.append(command)
        return "cmd_0000000000"


def _item(action: str = "auto") -> SimpleNamespace:
    return SimpleNamespace(target_name="local", rewritten="Get-Date",
                           tier="read_only", action=action, rule="test")


def _store_with_pending(action: str = "auto"):
    store = ApprovalStore()
    ap = store.add("@local Get-Date", _item(action))
    return store, ap


# ---------------------------------------------------------------- /api/type

def test_type_paused_returns_429_and_does_not_write(client, monkeypatch):
    monkeypatch.setattr(ctx, "paused", True)
    runner = RecordingRunner()
    monkeypatch.setattr(ctx, "runner", runner)

    r = client.post("/api/type", json={"text": "whoami", "submit": True},
                    headers=HEADERS)

    assert r.status_code == 429
    assert runner.typed == []


def test_type_not_paused_still_writes(client, monkeypatch):
    monkeypatch.setattr(ctx, "paused", False)
    runner = RecordingRunner()
    monkeypatch.setattr(ctx, "runner", runner)

    r = client.post("/api/type", json={"text": "whoami", "submit": True},
                    headers=HEADERS)

    assert r.status_code == 200
    assert runner.typed == [("whoami", True)]


# ---------------------------------------------------------------- /api/edit

def test_edit_paused_returns_429_before_approvals(client, monkeypatch):
    monkeypatch.setattr(ctx, "paused", True)

    class TrapApprovals:
        def get(self, _id):
            raise AssertionError("approvals.get вызван при paused")

        def pop(self, _id):
            raise AssertionError("approvals.pop вызван при paused")

        def update(self, *_a, **_k):
            raise AssertionError("approvals.update вызван при paused")

    monkeypatch.setattr(ctx, "approvals", TrapApprovals())

    r = client.post("/api/edit", json={"id": "apr_x", "raw": "@local Get-Date"},
                    headers=HEADERS)

    assert r.status_code == 429


def test_edit_auto_does_not_execute_if_approval_disappeared(client, monkeypatch):
    """Гонка с kill: approval исчез между get() и pop()."""
    monkeypatch.setattr(ctx, "paused", False)
    store, ap = _store_with_pending("auto")
    monkeypatch.setattr(ctx, "approvals", store)
    monkeypatch.setattr(store, "pop", lambda _id: None)
    calls = []

    async def fake_execute(*args, **kwargs):
        calls.append((args, kwargs))
        return {"ok": True}

    monkeypatch.setattr("server.main.execute", fake_execute)
    monkeypatch.setattr("server.main._plan_or_422",
                        lambda _raw: SimpleNamespace(items=[_item("auto")]))

    r = client.post("/api/edit", json={"id": ap.id, "raw": "@local Get-Date"},
                    headers=HEADERS)

    assert r.status_code == 404
    assert calls == []


def test_edit_update_race_returns_404(client, monkeypatch):
    monkeypatch.setattr(ctx, "paused", False)
    store, ap = _store_with_pending("confirm")
    monkeypatch.setattr(ctx, "approvals", store)
    monkeypatch.setattr(store, "update", lambda *_a, **_k: None)
    calls = []

    async def fake_execute(*args, **kwargs):
        calls.append((args, kwargs))
        return {"ok": True}

    monkeypatch.setattr("server.main.execute", fake_execute)
    monkeypatch.setattr("server.main._plan_or_422",
                        lambda _raw: SimpleNamespace(items=[_item("confirm")]))

    r = client.post("/api/edit", json={"id": ap.id, "raw": "@local Get-Date"},
                    headers=HEADERS)

    assert r.status_code == 404
    assert calls == []


def test_edit_auto_executes_when_not_paused(client, monkeypatch):
    monkeypatch.setattr(ctx, "paused", False)
    store, ap = _store_with_pending("auto")
    monkeypatch.setattr(ctx, "approvals", store)

    class FakeJournal:
        def append(self, _event):
            pass

    monkeypatch.setattr(ctx, "journal", FakeJournal())
    calls = []

    async def fake_execute(raw, item, approved, wait_seconds):
        calls.append((raw, item.action, approved, wait_seconds))
        return {"ok": True}

    monkeypatch.setattr("server.main.execute", fake_execute)
    monkeypatch.setattr("server.main._plan_or_422",
                        lambda _raw: SimpleNamespace(items=[_item("auto")]))

    r = client.post("/api/edit", json={"id": ap.id, "raw": "@local Get-Date"},
                    headers=HEADERS)

    assert r.status_code == 200
    assert calls == [("@local Get-Date", "auto", True, 15)]
    assert store.get(ap.id) is None


# ------------------------------------------------------- другие входы

def test_exec_paused_returns_429_before_pipeline(client, monkeypatch):
    monkeypatch.setattr(ctx, "paused", True)

    class TrapPipeline:
        def plan(self, _raw):
            raise AssertionError("pipeline.plan вызван при paused")

    monkeypatch.setattr(ctx, "pipeline", TrapPipeline())

    r = client.post("/api/exec", json={"raw": "@local Get-Date",
                                       "wait_seconds": 0},
                    headers=HEADERS)

    assert r.status_code == 429


def test_approve_paused_returns_429_before_pop(client, monkeypatch):
    monkeypatch.setattr(ctx, "paused", True)

    class TrapApprovals:
        def pop(self, _id):
            raise AssertionError("approvals.pop вызван при paused")

    monkeypatch.setattr(ctx, "approvals", TrapApprovals())

    r = client.post("/api/approve", json={"id": "apr_x"}, headers=HEADERS)

    assert r.status_code == 429


def test_kill_sets_paused_before_interrupt(client, monkeypatch):
    monkeypatch.setattr(ctx, "paused", False)
    seen = {}

    class KillRunner:
        def interrupt(self):
            seen["paused"] = ctx.paused
            return False

    class EmptyApprovals:
        def clear(self):
            return 0

    class OffBypass:
        def off(self):
            pass

    class FakeJournal:
        def append(self, _event):
            pass

    class FakeBus:
        def publish(self, *_a, **_k):
            pass

    monkeypatch.setattr(ctx, "runner", KillRunner())
    monkeypatch.setattr(ctx, "approvals", EmptyApprovals())
    monkeypatch.setattr(ctx, "bypass", OffBypass())
    monkeypatch.setattr(ctx, "journal", FakeJournal())
    monkeypatch.setattr(ctx, "bus", FakeBus())

    r = client.post("/api/kill", headers=HEADERS)

    assert r.status_code == 200
    assert seen["paused"] is True


def test_bypass_on_paused_returns_429(client, monkeypatch):
    monkeypatch.setattr(ctx, "paused", True)

    class TrapBypass:
        def on(self, *_a, **_k):
            raise AssertionError("bypass.on вызван при paused")

    monkeypatch.setattr(ctx, "bypass", TrapBypass())

    r = client.post("/api/bypass/on",
                    json={"level": "soft", "prod_ok": False},
                    headers=HEADERS)

    assert r.status_code == 429


def test_ext_exec_paused_does_not_plan_or_execute(client, monkeypatch):
    monkeypatch.setattr(ctx, "paused", True)

    class TrapPipeline:
        def plan(self, _raw):
            raise AssertionError("pipeline.plan вызван при paused")

    monkeypatch.setattr(ctx, "pipeline", TrapPipeline())

    r = client.post("/ext/exec", json={
        "raw": "@local Get-Date", "msg_hash": "h1",
        "url": "", "adapter": "zai",
    }, headers={**HEADERS, "origin": f"chrome-extension://{EXT_ID}"})

    assert r.status_code == 200
    data = r.json()
    assert data["ok"] is False
    assert "пауза" in data["reply_text"]


def test_execute_pause_during_resolve_does_not_start(monkeypatch):
    """Kill пришёл, пока резолвились секреты: start() не должен состояться."""
    monkeypatch.setattr(ctx, "paused", False)

    class PausingVault:
        def resolve(self, text):
            ctx.paused = True
            return text, set()

    class RecordingRunner:
        def __init__(self):
            self.starts = []

        def busy(self):
            return False

        def start(self, *args, **kwargs):
            self.starts.append((args, kwargs))
            return "cmd_0000000000"

    class AliveSession:
        def is_alive(self):
            return True

    runner = RecordingRunner()
    monkeypatch.setattr(ctx, "vault", PausingVault())
    monkeypatch.setattr(ctx, "runner", runner)
    monkeypatch.setattr(ctx, "session", AliveSession())

    with pytest.raises(HTTPException) as exc:
        asyncio.run(execute("@local Get-Date", _item("auto"),
                            approved=True, wait_seconds=0))

    assert exc.value.status_code == 429
    assert runner.starts == []


def test_execute_paused_raises_429(monkeypatch):
    monkeypatch.setattr(ctx, "paused", True)

    class TrapVault:
        def resolve(self, _text):
            raise AssertionError("vault.resolve вызван при paused")

    class TrapRunner:
        def busy(self):
            raise AssertionError("runner.busy вызван при paused")

    monkeypatch.setattr(ctx, "vault", TrapVault())
    monkeypatch.setattr(ctx, "runner", TrapRunner())

    with pytest.raises(HTTPException) as exc:
        asyncio.run(execute("@local Get-Date", _item("auto"),
                            approved=True, wait_seconds=0))

    assert exc.value.status_code == 429


# ------------------------------------------------------------ AllQueue

class FakeRec:
    def __init__(self, exec_id: str):
        self.id = exec_id
        self.command = "Get-Date"
        self.state = "DONE"
        self.exit_code = 0
        self.prompt_hint = None
        self.output_tail = "ok"
        self.created = 0.0
        self.finished = 0.0
        self.raw = "@local Get-Date"
        self.used_aliases: set[str] = set()


class FakeVault:
    def __init__(self, trap: bool = False):
        self.trap = trap
        self.resolved: list[str] = []

    def resolve(self, text: str):
        if self.trap:
            raise AssertionError("vault.resolve вызван при paused")
        self.resolved.append(text)
        return text, set()

    def mask(self, text: str, aliases=None) -> str:
        return text


class FakeRunner:
    def __init__(self):
        self.starts: list[str] = []
        self.records: dict[str, FakeRec] = {}

    def busy(self) -> bool:
        return False

    def start(self, command: str, raw: str = "", used_aliases=None) -> str:
        self.starts.append(command)
        exec_id = f"cmd_{len(self.starts):010d}"
        self.records[exec_id] = FakeRec(exec_id)
        return exec_id


class FakeBus:
    def __init__(self):
        self.events: list[tuple[str, dict]] = []

    def publish(self, kind: str, **data) -> None:
        self.events.append((kind, data))


class FakeJournal:
    def __init__(self):
        self.events: list[dict] = []

    def append(self, event: dict) -> None:
        self.events.append(event)


class FakeStats:
    def __init__(self):
        self.records: list[tuple[str, int]] = []

    def record(self, raw: str, rc: int) -> None:
        self.records.append((raw, rc))


class FakeHistory:
    def __init__(self):
        self.records: list[dict] = []

    def add(self, rec: dict) -> None:
        self.records.append(rec)


class FakeSession:
    def is_alive(self) -> bool:
        return True


class FakeBypass:
    active = False

    def tick(self) -> None:
        pass


def _all_plan() -> SimpleNamespace:
    items = [
        SimpleNamespace(target_name="a", rewritten="Get-Date",
                        tier="read_only", action="auto", rule="test"),
        SimpleNamespace(target_name="b", rewritten="Get-Date",
                        tier="read_only", action="auto", rule="test"),
    ]
    return SimpleNamespace(raw="@all Get-Date", items=items)


def _install_allqueue_ctx(monkeypatch, runner: FakeRunner,
                          vault: FakeVault) -> FakeBus:
    bus = FakeBus()
    monkeypatch.setattr(ctx, "cfg", {
        "output": {"chat_max_chars": 1500, "chat_head_chars": 700},
    })
    monkeypatch.setattr(ctx, "vault", vault)
    monkeypatch.setattr(ctx, "runner", runner)
    monkeypatch.setattr(ctx, "session", FakeSession())
    monkeypatch.setattr(ctx, "bypass", FakeBypass())
    monkeypatch.setattr(ctx, "journal", FakeJournal())
    monkeypatch.setattr(ctx, "stats", FakeStats())
    monkeypatch.setattr(ctx, "history", FakeHistory())
    monkeypatch.setattr(ctx, "bus", bus)
    return bus


def test_allqueue_paused_at_start_does_not_execute(monkeypatch):
    monkeypatch.setattr(ctx, "paused", True)
    runner = FakeRunner()
    bus = _install_allqueue_ctx(monkeypatch, runner, FakeVault(trap=True))

    results = asyncio.run(AllQueue().run(_all_plan(), approved=True,
                                         wait_seconds=0))

    assert runner.starts == []
    assert len(results) == 2
    assert all("paused" in r["error"] for r in results)
    assert bus.events[-1][0] == "all_done"


def test_allqueue_pause_during_resolve_does_not_start(monkeypatch):
    monkeypatch.setattr(ctx, "paused", False)
    runner = FakeRunner()
    vault = FakeVault()
    _install_allqueue_ctx(monkeypatch, runner, vault)

    def resolve_and_pause(text):
        ctx.paused = True
        return text, set()

    vault.resolve = resolve_and_pause

    results = asyncio.run(AllQueue().run(_all_plan(), approved=True,
                                         wait_seconds=0))

    assert runner.starts == []
    assert len(results) == 2
    assert all("paused" in r["error"] for r in results)


def test_allqueue_stops_after_pause_mid_series(monkeypatch):
    monkeypatch.setattr(ctx, "paused", False)
    runner = FakeRunner()
    bus = _install_allqueue_ctx(monkeypatch, runner, FakeVault())

    original_start = runner.start

    def start_and_pause(command, raw="", used_aliases=None):
        exec_id = original_start(command, raw, used_aliases)
        if len(runner.starts) == 1:
            ctx.paused = True
        return exec_id

    runner.start = start_and_pause

    results = asyncio.run(AllQueue().run(_all_plan(), approved=True,
                                         wait_seconds=0))

    assert len(runner.starts) == 1
    assert results[0]["state"] == "DONE"
    assert "paused" in results[1]["error"]
    assert bus.events[-1][0] == "all_done"
