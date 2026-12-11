"""Регрессии Low-пунктов старого аудита (temp/run_audit.py).

Покрывают:
- TC-036/037/040: Format-* и grep не должны быть destructive/fallback;
- TC-048: селектор в верхнем регистре равен нижнему;
- TC-122: since() не пересобирает неизменённый буфер;
- TC-166/190: 4-значный пин и блокировка после перебора;
- TC-169: пин не уходит в reply_text для чата;
- TC-231/232: lone surrogate в JSON -> 422, а не 500.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from server.main import app
from server.router.pipeline import Pipeline
from server.router.policy import PolicyEngine
from server.router.secrets import SecretVault
from server.router.targets import Target, TargetRegistry, UnknownSelector
from server.runtime import BypassState, EventBus, ctx
from server.state.store import ApprovalStore
from server.terminal.vt import OutputCapture

TOKEN = "test-token-FIXED"
EXT_ID = "abcdefghijklmnopabcdefghijklmnop"
HEADERS = {"X-Bridge-Token": TOKEN}


class FakeJournal:
    def __init__(self):
        self.events: list[dict] = []

    def append(self, event: dict) -> None:
        self.events.append(event)


class FakeHistory:
    def __init__(self):
        self.records: list[dict] = []

    def add(self, rec: dict) -> None:
        self.records.append(rec)


def _hosts(tmp_path, text: str):
    p = tmp_path / "hosts.yaml"
    p.write_text(text, encoding="utf-8")
    return TargetRegistry(p)


def _client(monkeypatch, **attrs):
    cfg = {
        "auth": {"header": "X-Bridge-Token", "token": TOKEN,
                 "extension_id": EXT_ID},
        "output": {"chat_max_chars": 1500, "chat_head_chars": 700,
                   "tail_lines": 40},
        "paths": {"log_dir": str(attrs.pop("log_dir", "."))},
        "terminal": {},
    }
    monkeypatch.setattr(ctx, "cfg", cfg, raising=False)
    for name, value in attrs.items():
        monkeypatch.setattr(ctx, name, value, raising=False)
    return TestClient(app, base_url="http://127.0.0.1:8765",
                      raise_server_exceptions=False)


def test_policy_formatting_and_grep_are_read_only():
    pe = PolicyEngine()
    tgt = Target(name="vps1", type="ssh", scope="vps")
    for command in (
        "Get-Process | Format-Table",
        "Get-ChildItem | Format-List",
        "grep -r foo /etc",
        "lsblk -o NAME,SIZE",
    ):
        dec = pe.classify(tgt, command)
        assert (dec.tier, dec.action) == ("read_only", "auto"), command


def test_uppercase_target_selector_resolves_like_lowercase(tmp_path):
    reg = _hosts(tmp_path, """
targets:
  vps1: {type: ssh, host: 203.0.113.10, user: root}
""")
    pipeline = Pipeline(reg, PolicyEngine(),
                        SecretVault(tmp_path / "secrets.yaml"))
    item = pipeline.plan("@VPS1 ls").items[0]
    assert item.target_name == "vps1"
    assert (item.tier, item.action) == ("read_only", "auto")


def test_ambiguous_target_case_is_not_guessed(tmp_path):
    reg = _hosts(tmp_path, """
targets:
  foo: {type: ssh, host: 203.0.113.10, user: root}
  Foo: {type: ssh, host: 203.0.113.11, user: root}
""")
    assert reg.resolve("foo")[0].name == "foo"
    assert reg.resolve("Foo")[0].name == "Foo"
    with pytest.raises(UnknownSelector):
        reg.resolve("FOO")


def test_output_capture_since_cache_stays_correct_after_feed():
    cap = OutputCapture(max_chars=1000)
    cap.feed("\x1b[31mone\x1b[0m\n")
    first = cap.since(0)
    assert first == "one\n"
    assert cap.since(0) == first
    cap.feed("two\n")
    assert cap.since(0) == "one\ntwo\n"


def test_event_bus_since_after_capacity_trim():
    bus = EventBus(capacity=3)
    for _ in range(5):
        bus.publish("x")
    assert [e["id"] for e in bus.since(3)] == [4, 5]
    assert bus.since(5) == []


def test_pin_has_four_digits_and_many_variants():
    store = ApprovalStore()
    codes = {store.add("x").code for _ in range(5000)}
    assert all(len(code) == 4 and code.isdigit() for code in codes)
    assert len(codes) >= 1000


def test_pin_lockout_after_five_wrong_attempts(monkeypatch):
    store = ApprovalStore()
    item = SimpleNamespace(rewritten="touch x", tier="reversible",
                           action="confirm_id", rule="test",
                           target_name="local")
    ap = store.add("touch x", item)
    client = _client(monkeypatch, approvals=store, bypass=BypassState(),
                     paused=False, journal=FakeJournal())

    wrong = "0000" if ap.code != "0000" else "0001"
    for _ in range(4):
        r = client.post("/api/approve", headers=HEADERS,
                        json={"id": ap.id, "typed": wrong})
        assert r.status_code == 403
        assert store.get(ap.id) is not None

    r = client.post("/api/approve", headers=HEADERS,
                    json={"id": ap.id, "typed": wrong})
    assert r.status_code == 403
    assert store.get(ap.id) is None
    assert store.is_locked(ap.id)

    # Повтор после блокировки — отказ, а не «already_done».
    r = client.post("/api/approve", headers=HEADERS,
                    json={"id": ap.id, "typed": ap.code})
    assert r.status_code == 403


def test_ext_exec_reply_does_not_leak_pin(monkeypatch, tmp_path):
    reg = _hosts(tmp_path, """
targets:
  vps1: {type: ssh, host: 203.0.113.10, user: root}
""")
    store = ApprovalStore()
    pipeline = Pipeline(reg, PolicyEngine(),
                        SecretVault(tmp_path / "secrets.yaml"))
    client = _client(monkeypatch, approvals=store, bypass=BypassState(),
                     paused=False, journal=FakeJournal(),
                     history=FakeHistory(), pipeline=pipeline,
                     registry=reg)
    r = client.post(
        "/ext/exec",
        headers={**HEADERS, "Origin": f"chrome-extension://{EXT_ID}"},
        json={"raw": "@local touch x", "msg_hash": "low-pin-leak"},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["executed"] is False
    code = store.get(data["approval_id"]).code
    assert code not in data["reply_text"]
    assert "пин" in data["reply_text"]


def test_lone_surrogate_json_returns_422_not_500(monkeypatch):
    client = _client(monkeypatch, paused=False)
    headers = {**HEADERS, "Content-Type": "application/json"}

    r = client.post("/api/exec", headers=headers,
                    content=b'{"raw": "@local echo \\ud83d"}')
    assert r.status_code == 422, r.text

    r = client.post("/api/file", headers=headers,
                    content=b'{"path": "C:\\\\a.txt", "content": "\\ud83d"}')
    assert r.status_code == 422, r.text
