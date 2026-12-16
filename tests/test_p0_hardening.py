"""Регрессии P0: обходы policy, утечки секретов, jobs type, boot, VT, approve.

Каждый тест закрывает дефект, найденный аудитом `temp/run_audit.py`
(TC-001..009, 077/078, 142/144, 175, 191/192, 194) и исправленный в P0.
"""
from __future__ import annotations

import asyncio
import random
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from server import runtime
from server.main import app
from server.router import syntax
from server.router.policy import PolicyEngine
from server.router.secrets import SecretVault
from server.router.targets import Target, TargetRegistry
from server.router.pipeline import Pipeline
from server.runtime import BypassState, ctx, is_jobs_command, rec_view
from server.state.runner import ExecRecord, ExecRunner
from server.state.store import ApprovalStore
from server.terminal.vt import ScreenView

BASE = "http://127.0.0.1:8765"
TOKEN = "test-token"
EXT_ID = "hbbmmgjihcejghmceagkdbdmfnaaaoie"
HEADERS = {"X-Bridge-Token": TOKEN}

LOCAL = Target("local", "powershell", "windows-local")
DEV = Target("vps2", "ssh", "vps", tags=("dev",))


# ================================================== policy: синтаксические guard-ы

# Конструкции, которые исполняют код «внутри» сегмента, не должны давать auto:
# guard:shell_syntax (подстановки, scriptblock, скобки) либо default-deny.
@pytest.mark.parametrize("command,rule", [
    (r"Get-Date | ForEach-Object { Remove-Item C:\data\important.txt }",
     "guard:shell_syntax"),
    (r"Get-Date $(Remove-Item C:\x)", "guard:shell_syntax"),
    ("Get-Date `Remove-Item C:\\x`", "guard:shell_syntax"),
    ('Write-Output "value $(Get-Date)"', "guard:shell_syntax"),
    (r"Invoke-Expression 'Remove-Item C:\x'", "fallback:default-deny"),
])
def test_syntax_guard_blocks_auto(command, rule):
    d = PolicyEngine().classify(LOCAL, command)
    assert d.action == "confirm_id"
    assert d.tier == "reversible"
    assert rule in d.rule


# Экранированные кавычки не открывают строку, поэтому ; после них — настоящий
# разделитель: опасный сегмент классифицируется отдельно (composite).
@pytest.mark.parametrize("command", [
    r'Get-Date \"x\" ; Remove-Item C:\x',
    r"echo it\'s ; touch /tmp/pwned",
])
def test_escaped_quotes_do_not_hide_separator(command):
    d = PolicyEngine().classify(LOCAL, command)
    assert d.tier == "reversible"
    assert d.action == "confirm_id"
    assert d.rule.endswith(":composite")
    d = PolicyEngine().classify(DEV, command)
    assert d.action != "auto"


@pytest.mark.parametrize("command,expected", [
    (r"Get-Date $(Remove-Item C:\x)", True),
    ('echo "x $(whoami)"', True),
    ("echo 'x $(whoami)'", False),          # одинарные кавычки — литерал
    ("echo `whoami`", True),
    ("echo 'a `b` c'", False),
    ("echo hi", False),
])
def test_syntax_command_substitution(command, expected):
    assert syntax.has_command_substitution(command) is expected


@pytest.mark.parametrize("command,expected", [
    ("Get-Process | Where-Object { $_.CPU -gt 1 }", True),
    ("Write-Output 'literal {x}'", False),
    ("echo hi", False),
])
def test_syntax_unquoted_brace(command, expected):
    assert syntax.has_unquoted_brace(command) is expected


@pytest.mark.parametrize("command,expected", [
    ("echo hi > f", True),
    ("echo hi 2>&1", False),
    ("echo '>' hi", False),
    ('echo ">" hi', False),
    ("echo hi &> f", True),
])
def test_syntax_unquoted_redirect(command, expected):
    assert syntax.has_unquoted_redirect(command) is expected


def test_syntax_split_segments_respects_quotes():
    assert [s.strip() for s in syntax.split_segments("ls; echo 'a;b' | wc")] == \
        ["ls", "echo 'a;b'", "wc"]


def test_literal_single_quotes_stay_auto():
    command = "Write-Output 'literal $(not executed) {x}'"
    d = PolicyEngine().classify(LOCAL, command)
    assert (d.tier, d.action) == ("read_only", "auto")


@pytest.mark.parametrize("command", [
    r"Get-Content config\secrets.yaml",
    r"Get-Content config\token.secret",
    r"cat ~/.ssh/id_rsa",
    r"cat config/.env",
    r"Get-Content .env",
    r"Get-Content 'secrets.yaml'",
])
def test_sensitive_paths_force_confirm_id(command):
    d = PolicyEngine().classify(DEV, command)
    assert d.action == "confirm_id"
    assert d.tier != "read_only"
    assert "hardgate:sensitive_path" in d.rule


def test_read_only_control_still_auto():
    d = PolicyEngine().classify(DEV, "ufw status")
    assert (d.tier, d.action) == ("read_only", "auto")
    d = PolicyEngine().classify(LOCAL, "echo hi 2>&1")
    assert (d.tier, d.action) == ("read_only", "auto")


# ================================================================ secrets

@pytest.fixture()
def vault(tmp_path):
    path = tmp_path / "secrets.yaml"
    path.write_text(
        'secrets:\n'
        '  p_mt: "Rtr0.Pass1"\n'
        '  p_win: "Pa$$w0rd1"\n'
        '  short: "ab12"\n',
        encoding="utf-8",
    )
    return SecretVault(path)


def test_mask_output_masks_secret_not_used_in_command(vault):
    out = vault.mask_output("cfg: Pa$$w0rd1", set())
    assert "Pa$$w0rd1" not in out
    assert "{{p_win}}" in out


@pytest.mark.parametrize("text,secret", [
    ("xPa$$w0rd1y", "Pa$$w0rd1"),
    ("The password is Pa$$w0rd1.", "Pa$$w0rd1"),
    ("Rtr0.Pass1x", "Rtr0.Pass1"),
])
def test_mask_output_masks_adjacent_and_punctuation(vault, text, secret):
    out = vault.mask_output(text)
    assert secret not in out


def test_mask_output_longest_value_first(tmp_path):
    path = tmp_path / "secrets.yaml"
    path.write_text(
        'secrets:\n  long: "abcdef"\n  short: "abc"\n',
        encoding="utf-8",
    )
    v = SecretVault(path)
    assert v.mask_output("abcdef") == "{{long}}"


def test_legacy_mask_still_alias_gated(vault):
    assert vault.mask("cfg: Pa$$w0rd1", set()) == "cfg: Pa$$w0rd1"
    assert vault.mask("cfg: Pa$$w0rd1", {"p_win"}) == "cfg: {{p_win}}"


def test_rec_view_masks_command_output_and_hint(vault):
    rec = SimpleNamespace(
        id="cmd_0123456789",
        command=r"Get-Content config\secrets.yaml p_mt=Rtr0.Pass1",
        state="DONE",
        exit_code=0,
        prompt_hint="password: Pa$$w0rd1",
        output_tail="p_mt: Rtr0.Pass1",
        created=1.0,
        finished=2.0,
        # В команде маскируем только реально подставленный секрет;
        # неиспользованные значения не должны портить текст команды.
        used_aliases={"p_mt"},
    )
    view = rec_view(rec, vault)
    blob = repr(view)
    assert "Rtr0.Pass1" not in blob
    assert "Pa$$w0rd1" not in blob
    assert "{{p_mt}}" in blob and "{{p_win}}" in blob


def test_approval_store_view_masks_raw(vault):
    store = ApprovalStore(mask_fn=vault.mask_output)
    store.add("echo Pa$$w0rd1", None)
    row = store.view()[0]
    assert "Pa$$w0rd1" not in row["raw"]
    assert "{{p_win}}" in row["raw"]


class _Capture:
    def __init__(self, text: str):
        self.text = text

    def since(self, pos: int) -> str:
        return self.text[pos:]

    def __len__(self) -> int:
        return len(self.text)


class _Session:
    def __init__(self, text: str):
        self.capture = _Capture(text)

    def is_alive(self) -> bool:
        return True


class _Journal:
    def __init__(self):
        self.events: list[dict] = []

    def append(self, event: dict) -> None:
        self.events.append(event)


def test_runner_output_tail_masks_unused_secret(vault):
    nonce = "0123456789abcdef"
    text = "p_mt: Rtr0.Pass1\r\n__RDY_" + nonce + "_0__\r\n"
    runner = ExecRunner(_Session(text), {}, _Journal(),
                        mask_fn=vault.mask_output)
    rec = ExecRecord(id="cmd_0123456789",
                     command=r"Get-Content config\secrets.yaml",
                     nonce=nonce)
    runner.records[rec.id] = rec

    runner._finish(rec, "DONE", 30)

    assert rec.state == "DONE"
    assert "Rtr0.Pass1" not in rec.output_tail
    assert "{{p_mt}}" in rec.output_tail


# ================================================================ jobs type

def test_jobs_regex_rejects_embedded_newlines():
    assert is_jobs_command(
        "@local jobs type cmd_0123456789 y\nRemove-Item C:\\x") is None
    assert is_jobs_command(
        "@local jobs type cmd_0123456789 y\rRemove-Item C:\\x") is None
    match = is_jobs_command("@local jobs type cmd_0123456789 y")
    assert match is not None and match.group("arg") == "y"


class _JobsRunner:
    def __init__(self, rec):
        self.records = {rec.id: rec}
        self.current_id = rec.id
        self.typed: list[tuple[str, bool]] = []

    def type_text(self, text: str, submit: bool = True) -> None:
        self.typed.append((text, submit))


def _jobs_rec(state: str = "RUNNING"):
    return SimpleNamespace(
        id="cmd_0123456789", command="ping", raw="ping",
        state=state, exit_code=None, output_tail="", prompt_hint=None,
        created=time.time(), finished=None, used_aliases=set(),
    )


@pytest.fixture()
def jobs_env(monkeypatch):
    journal = _Journal()
    rec = _jobs_rec()
    runner = _JobsRunner(rec)
    monkeypatch.setattr(ctx, "runner", runner, raising=False)
    monkeypatch.setattr(ctx, "journal", journal, raising=False)
    return SimpleNamespace(rec=rec, runner=runner, journal=journal)


def test_jobs_type_only_in_needs_input(jobs_env):
    res = asyncio.run(
        runtime.handle_jobs("type", jobs_env.rec.id, "y", "zai"))
    assert res["ok"] is False
    assert "NEEDS_INPUT" in res["reply_text"]
    assert jobs_env.runner.typed == []


def test_jobs_type_rejects_embedded_newline(jobs_env):
    jobs_env.rec.state = "NEEDS_INPUT"
    res = asyncio.run(
        runtime.handle_jobs("type", jobs_env.rec.id, "y\nRemove-Item C:\\x",
                            "zai"))
    assert res["ok"] is False
    assert "перевод строки" in res["reply_text"]
    assert jobs_env.runner.typed == []


def test_jobs_type_accepts_single_line_in_needs_input(jobs_env):
    jobs_env.rec.state = "NEEDS_INPUT"
    res = asyncio.run(
        runtime.handle_jobs("type", jobs_env.rec.id, "y", "zai"))
    assert res["ok"] is True
    assert jobs_env.runner.typed == [("y", True)]


# ==================================================================== boot

@pytest.fixture()
def boot_cfg(monkeypatch):
    monkeypatch.setattr(ctx, "cfg", {
        "auth": {"header": "X-Bridge-Token", "token": TOKEN,
                 "extension_id": EXT_ID},
        "server": {"host": "127.0.0.1", "port": 8765},
    }, raising=False)


def test_boot_rejects_dns_rebinding_host(boot_cfg):
    evil = TestClient(app, base_url="http://evil.example:8765")
    r = evil.get("/api/boot", headers={"Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 403
    assert TOKEN not in r.text


def test_boot_allows_configured_host(boot_cfg):
    client = TestClient(app, base_url=BASE)
    r = client.get("/api/boot", headers={"Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 200
    assert r.json() == {"token": TOKEN}


def test_boot_rejects_foreign_origin(boot_cfg):
    client = TestClient(app, base_url=BASE)
    r = client.get("/api/boot", headers={
        "Origin": "http://evil.example:8765",
        "Sec-Fetch-Site": "same-origin",
    })
    assert r.status_code == 403
    assert TOKEN not in r.text


def test_boot_extension_header_still_works(boot_cfg):
    client = TestClient(app, base_url=BASE)
    r = client.get("/api/boot", headers={"X-Bridge-Extension-Id": EXT_ID})
    assert r.status_code == 200
    assert r.json() == {"token": TOKEN}


# ====================================================================== VT

def test_screen_view_survives_pyte_error():
    view = ScreenView(80, 24)
    view.feed("\x1b[2;B")
    assert view._feed_errors >= 1

    view.feed("hello\r\n")
    assert "hello" in view.text()


def test_screen_view_reset_keeps_resized_geometry():
    view = ScreenView(80, 24)
    view.resize(120, 40)
    view.feed("\x1b[2;3;4X")
    assert view.screen.columns == 120
    assert view.screen.lines == 40


def test_screen_view_fuzz_never_raises():
    rnd = random.Random(20261110)
    alphabet = (
        "\x1b[];?0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        "abcdefghijklmnopqrstuvwxyz@`~!$%^&*()-_=+{}|\\/:.,\r\n\t "
    )
    view = ScreenView(80, 24)
    for _ in range(3000):
        view.feed("".join(rnd.choice(alphabet)
                          for _ in range(rnd.randint(1, 40))))
    view.feed(b"\xff\xfe\x1b[2;B")
    view.feed("tail")
    assert "tail" in view.text()


# ================================================================= approve

class _FakeRunner:
    def __init__(self):
        self.current_id = None

    def busy(self) -> bool:
        return False


class _FakeSession:
    def is_alive(self) -> bool:
        return True


class _FakeBus:
    def __init__(self):
        self.events: list[tuple[str, dict]] = []

    def publish(self, kind: str, **data) -> None:
        self.events.append((kind, data))


class _FakeHistory:
    def __init__(self):
        self.records: list[dict] = []

    def add(self, rec: dict) -> None:
        self.records.append(rec)


def _approve_item(action: str = "confirm_id"):
    return SimpleNamespace(target_name="local", rewritten="Get-Date",
                           tier="read_only", action=action, rule="test")


@pytest.fixture()
def approve_env(monkeypatch):
    monkeypatch.setattr(ctx, "cfg", {
        "auth": {"header": "X-Bridge-Token", "token": TOKEN,
                 "extension_id": EXT_ID},
        "output": {"chat_max_chars": 1500, "chat_head_chars": 700,
                   "chat_cmd_chars": 80},
        "server": {"host": "127.0.0.1", "port": 8765},
    }, raising=False)
    store = ApprovalStore()
    calls: list[dict] = []

    async def fake_execute(raw, item, approved, wait_seconds=0, **_kwargs):
        calls.append({"raw": raw, "approved": approved,
                      "wait_seconds": wait_seconds})
        return {"id": "cmd_0123456789", "command": item.rewritten,
                "state": "DONE", "exit_code": 0, "prompt_hint": None,
                "output_tail": "ok", "created": 0.0, "finished": 0.0}

    monkeypatch.setattr("server.main.execute", fake_execute)
    monkeypatch.setattr(ctx, "approvals", store, raising=False)
    monkeypatch.setattr(ctx, "bypass", BypassState(), raising=False)
    monkeypatch.setattr(ctx, "journal", _Journal(), raising=False)
    monkeypatch.setattr(ctx, "bus", _FakeBus(), raising=False)
    monkeypatch.setattr(ctx, "history", _FakeHistory(), raising=False)
    monkeypatch.setattr(ctx, "runner", _FakeRunner(), raising=False)
    monkeypatch.setattr(ctx, "session", _FakeSession(), raising=False)
    monkeypatch.setattr(ctx, "paused", False, raising=False)
    return SimpleNamespace(
        store=store, calls=calls,
        client=TestClient(app, base_url=BASE),
    )


def _post_approve(env, approval_id: str, typed=None):
    body = {"id": approval_id}
    if typed is not None:
        body["typed"] = typed
    return env.client.post("/api/approve", json=body, headers=HEADERS)


def test_approve_rejects_non_ascii_pin(approve_env):
    ap = approve_env.store.add("@local Get-Date", _approve_item())
    r = _post_approve(approve_env, ap.id, "１２")  # fullwidth digits

    assert r.status_code == 403
    assert approve_env.calls == []
    assert approve_env.store.get(ap.id) is not None


def test_approve_403_does_not_leak_pin(approve_env):
    ap = approve_env.store.add("@local Get-Date", _approve_item())
    wrong = "00" if ap.code != "00" else "01"
    r = _post_approve(approve_env, ap.id, wrong)

    assert r.status_code == 403
    detail = r.json()["detail"]
    assert ap.code not in detail
    assert "пин" in detail
    assert approve_env.calls == []
    assert approve_env.store.get(ap.id) is not None


def test_approve_soft_card_requires_pin_when_bypass_off(approve_env):
    ap = approve_env.store.add("@local Get-Date", _approve_item(),
                               bypass_soft=True)
    r = _post_approve(approve_env, ap.id)

    assert r.status_code == 403
    assert approve_env.calls == []
    assert approve_env.store.get(ap.id) is not None


def test_approve_uses_current_soft_bypass(approve_env):
    ap = approve_env.store.add("@local Get-Date", _approve_item(),
                               bypass_soft=False)
    ctx.bypass.on("soft", False)

    r = _post_approve(approve_env, ap.id)

    assert r.status_code == 200, r.text
    assert len(approve_env.calls) == 1
    assert approve_env.calls[0]["approved"] is True


def test_approve_accepts_valid_pin(approve_env):
    ap = approve_env.store.add("@local Get-Date", _approve_item())
    r = _post_approve(approve_env, ap.id, ap.code)

    assert r.status_code == 200, r.text
    assert len(approve_env.calls) == 1
    assert approve_env.store.get(ap.id) is None


# ======================================================== /api/exec card

HOSTS = """
targets:
  vps1: {type: ssh, host: 203.0.113.10, user: root, port: 22, tags: [node, prod]}
  vps2: {type: ssh, host: 198.51.100.7, user: root, port: 22, tags: [node, dev]}
"""


@pytest.fixture()
def exec_env(tmp_path, monkeypatch):
    hosts = tmp_path / "hosts.yaml"
    hosts.write_text(HOSTS, encoding="utf-8")
    registry = TargetRegistry(hosts)
    monkeypatch.setattr(ctx, "cfg", {
        "auth": {"header": "X-Bridge-Token", "token": TOKEN,
                 "extension_id": EXT_ID},
        "output": {"chat_max_chars": 1500, "chat_head_chars": 700,
                   "chat_cmd_chars": 80},
        "server": {"host": "127.0.0.1", "port": 8765},
    }, raising=False)
    monkeypatch.setattr(ctx, "registry", registry, raising=False)
    monkeypatch.setattr(
        ctx, "pipeline",
        Pipeline(registry, PolicyEngine(),
                 SecretVault(tmp_path / "secrets.yaml")),
        raising=False,
    )
    monkeypatch.setattr(ctx, "approvals", ApprovalStore(), raising=False)
    monkeypatch.setattr(ctx, "bypass", BypassState(), raising=False)
    monkeypatch.setattr(ctx, "journal", _Journal(), raising=False)
    monkeypatch.setattr(ctx, "bus", _FakeBus(), raising=False)
    monkeypatch.setattr(ctx, "history", _FakeHistory(), raising=False)
    monkeypatch.setattr(ctx, "paused", False, raising=False)
    started: list[str] = []

    async def fake_execute(raw, item, approved, wait_seconds=0, **_kwargs):
        started.append(raw)
        return {"id": "cmd_0123456789", "command": item.rewritten,
                "state": "DONE", "exit_code": 0, "prompt_hint": None,
                "output_tail": "ok", "created": 0.0, "finished": 0.0}

    monkeypatch.setattr("server.main.execute", fake_execute)
    return SimpleNamespace(
        store=ctx.approvals, started=started,
        client=TestClient(app, base_url=BASE),
    )


def test_api_exec_scriptblock_creates_card_not_execution(exec_env):
    raw = (r"@local Get-Date | ForEach-Object "
           r"{ Remove-Item C:\data\important.txt }")
    r = exec_env.client.post("/api/exec", json={"raw": raw},
                             headers=HEADERS)

    assert r.status_code == 200, r.text
    data = r.json()
    assert data["status"] == "awaiting_approval"
    assert data["tier"] == "reversible"
    assert data["action"] == "confirm_id"
    assert exec_env.started == []


def test_api_exec_sensitive_path_creates_card(exec_env):
    r = exec_env.client.post(
        "/api/exec", json={"raw": r"@local Get-Content config\secrets.yaml"},
        headers=HEADERS)

    assert r.status_code == 200, r.text
    data = r.json()
    assert data["status"] == "awaiting_approval"
    assert data["action"] == "confirm_id"
    assert exec_env.started == []
