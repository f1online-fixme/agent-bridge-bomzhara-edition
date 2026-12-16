"""BYPASS-матрица: destructive на prod требует и FULL, и prod_ok.

Регрессия: `bypass_allows()` проверял destructive раньше prod и возвращал
`level == "full"`, игнорируя `prod_ok`. В результате FULL + prod_ok=false
исполнял `rm -rf` на prod-цели без карточки и пина, хотя UI обещал
«destructive on prod targets will still require pin».
"""
from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from server.main import app
from server.router.pipeline import Pipeline
from server.router.policy import PolicyEngine
from server.router.secrets import SecretVault
from server.router.targets import TargetRegistry
from server.runtime import BypassState, bypass_allows, ctx
from server.state.store import ApprovalStore

BASE = "http://127.0.0.1:8765"
TOKEN = "test-token"
EXT_ID = "hbbmmgjihcejghmceagkdbdmfnaaaoie"
HEADERS = {"X-Bridge-Token": TOKEN}
EXT_HEADERS = {**HEADERS, "origin": f"chrome-extension://{EXT_ID}"}

HOSTS = """
targets:
  vps1: {type: ssh, host: 203.0.113.10, user: root, port: 22, tags: [node, prod]}
  vps2: {type: ssh, host: 198.51.100.7, user: root, port: 22, tags: [node, dev]}
"""

DESTRUCTIVE_PROD = "@vps1 rm -rf /tmp/x"
DESTRUCTIVE_DEV = "@vps2 rm -rf /tmp/x"
SAFE_PROD = "@vps1 ufw status"
SAFE_DEV = "@vps2 ufw status"


class FakeHistory:
    def __init__(self):
        self.records: list[dict] = []

    def add(self, rec: dict) -> None:
        self.records.append(rec)


class FakeJournal:
    def __init__(self):
        self.events: list[dict] = []

    def append(self, event: dict) -> None:
        self.events.append(event)


class FakeBus:
    def __init__(self):
        self.events: list[tuple[str, dict]] = []

    def publish(self, kind: str, **data) -> None:
        self.events.append((kind, data))


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(ctx, "cfg", {
        "auth": {"header": "X-Bridge-Token", "token": TOKEN,
                 "extension_id": EXT_ID},
        "output": {"chat_max_chars": 1500, "chat_head_chars": 700,
                   "chat_cmd_chars": 80},
    })
    return TestClient(app, base_url=BASE)


@pytest.fixture()
def state(tmp_path, monkeypatch):
    hp = tmp_path / "hosts.yaml"
    hp.write_text(HOSTS, encoding="utf-8")
    reg = TargetRegistry(hp)
    monkeypatch.setattr(ctx, "registry", reg, raising=False)
    monkeypatch.setattr(ctx, "bypass", BypassState(), raising=False)
    monkeypatch.setattr(
        ctx, "pipeline",
        Pipeline(reg, PolicyEngine(), SecretVault(tmp_path / "secrets.yaml")),
        raising=False,
    )
    monkeypatch.setattr(ctx, "approvals", ApprovalStore(), raising=False)
    monkeypatch.setattr(ctx, "history", FakeHistory(), raising=False)
    monkeypatch.setattr(ctx, "journal", FakeJournal(), raising=False)
    monkeypatch.setattr(ctx, "bus", FakeBus(), raising=False)
    monkeypatch.setattr(ctx, "paused", False, raising=False)
    return ctx


def _item(raw: str):
    return ctx.pipeline.plan(raw).items[0]


def _install_fake_execute(monkeypatch, calls: list[dict]) -> None:
    async def fake_execute(raw, item, approved, wait_seconds=0, **_kwargs):
        calls.append({"raw": raw, "target": item.target_name,
                      "tier": item.tier, "approved": approved,
                      "wait_seconds": wait_seconds})
        return {"id": "cmd_0000000001", "command": item.rewritten,
                "state": "DONE", "exit_code": 0, "prompt_hint": None,
                "output_tail": "ok", "created": 0.0, "finished": 0.0}

    monkeypatch.setattr("server.main.execute", fake_execute)


# --------------------------------------------------------------- unit matrix

def test_bypass_matrix_unit(state):
    bp = ctx.bypass
    destructive_prod = _item(DESTRUCTIVE_PROD)
    destructive_dev = _item(DESTRUCTIVE_DEV)
    safe_prod = _item(SAFE_PROD)
    safe_dev = _item(SAFE_DEV)

    assert destructive_prod.tier == "destructive"
    assert destructive_prod.action == "confirm_id"
    assert destructive_dev.tier == "destructive"
    assert safe_prod.tier == "read_only"
    assert safe_dev.tier == "read_only"

    # FULL без prod_ok: destructive на prod — нельзя, на dev — можно.
    bp.on("full", False)
    assert bypass_allows(destructive_prod) is False
    assert bypass_allows(destructive_dev) is True
    assert bypass_allows(safe_prod) is False
    assert bypass_allows(safe_dev) is True

    # FULL + prod_ok: prod-цели разрешены.
    bp.on("full", True)
    assert bypass_allows(destructive_prod) is True
    assert bypass_allows(safe_prod) is True

    # Повторное включение FULL без prod_ok снимает доступ к prod.
    bp.on("full", False)
    assert bypass_allows(destructive_prod) is False

    # SOFT: destructive запрещён везде; prod_ok принудительно сбрасывается.
    bp.on("soft", True)
    assert bp.prod_ok is False
    assert bypass_allows(destructive_prod) is False
    assert bypass_allows(destructive_dev) is False
    assert bypass_allows(safe_prod) is False
    assert bypass_allows(safe_dev) is True


# ----------------------------------------------------------------- /api/exec

def test_api_exec_destructive_prod_full_without_prod_ok_creates_card(
        client, state, monkeypatch):
    calls: list[dict] = []
    _install_fake_execute(monkeypatch, calls)
    state.bypass.on("full", False)

    r = client.post("/api/exec",
                    json={"raw": DESTRUCTIVE_PROD, "wait_seconds": 0},
                    headers=HEADERS)

    assert r.status_code == 200, r.text
    data = r.json()
    assert data["status"] == "awaiting_approval"
    assert data["tier"] == "destructive"
    assert calls == []

    ap = state.approvals.get(data["approval_id"])
    assert ap is not None
    assert ap.bypass_soft is False, "FULL-карточка обязана требовать PIN"


def test_api_exec_destructive_prod_full_with_prod_ok_executes(
        client, state, monkeypatch):
    calls: list[dict] = []
    _install_fake_execute(monkeypatch, calls)
    state.bypass.on("full", True)

    r = client.post("/api/exec",
                    json={"raw": DESTRUCTIVE_PROD, "wait_seconds": 0},
                    headers=HEADERS)

    assert r.status_code == 200, r.text
    assert r.json()["id"] == "cmd_0000000001"
    assert len(calls) == 1
    assert calls[0]["target"] == "vps1"
    assert calls[0]["approved"] is True


def test_api_exec_destructive_dev_full_without_prod_ok_executes(
        client, state, monkeypatch):
    calls: list[dict] = []
    _install_fake_execute(monkeypatch, calls)
    state.bypass.on("full", False)

    r = client.post("/api/exec",
                    json={"raw": DESTRUCTIVE_DEV, "wait_seconds": 0},
                    headers=HEADERS)

    assert r.status_code == 200, r.text
    assert len(calls) == 1
    assert calls[0]["target"] == "vps2"


def test_api_exec_destructive_prod_soft_creates_card_without_pin(
        client, state, monkeypatch):
    calls: list[dict] = []
    _install_fake_execute(monkeypatch, calls)
    state.bypass.on("soft", False)

    r = client.post("/api/exec",
                    json={"raw": DESTRUCTIVE_PROD, "wait_seconds": 0},
                    headers=HEADERS)

    assert r.status_code == 200, r.text
    data = r.json()
    assert data["status"] == "awaiting_approval"
    assert calls == []
    ap = state.approvals.get(data["approval_id"])
    assert ap is not None
    assert ap.bypass_soft is True, "SOFT-карточка не требует PIN"


# ----------------------------------------------------------------- /ext/exec

def _ext_payload(raw: str) -> dict:
    return {"raw": raw, "msg_hash": uuid.uuid4().hex,
            "url": "", "adapter": "zai", "wait_seconds": 0}


def test_ext_exec_destructive_prod_full_without_prod_ok_returns_card(
        client, state, monkeypatch):
    calls: list[dict] = []
    _install_fake_execute(monkeypatch, calls)
    state.bypass.on("full", False)

    r = client.post("/ext/exec", json=_ext_payload(DESTRUCTIVE_PROD),
                    headers=EXT_HEADERS)

    assert r.status_code == 200, r.text
    data = r.json()
    assert data["ok"] is True
    assert data["executed"] is False
    assert "пин" in data["reply_text"]
    assert calls == []

    ap = state.approvals.get(data["approval_id"])
    assert ap is not None
    assert ap.bypass_soft is False


def test_ext_exec_destructive_prod_full_with_prod_ok_executes(
        client, state, monkeypatch):
    calls: list[dict] = []
    _install_fake_execute(monkeypatch, calls)
    state.bypass.on("full", True)

    r = client.post("/ext/exec", json=_ext_payload(DESTRUCTIVE_PROD),
                    headers=EXT_HEADERS)

    assert r.status_code == 200, r.text
    data = r.json()
    assert data["ok"] is True
    assert data["executed"] is True
    assert data["exec_id"] == "cmd_0000000001"
    assert len(calls) == 1
    assert state.bus.events[-1][0] == "exec_done"
