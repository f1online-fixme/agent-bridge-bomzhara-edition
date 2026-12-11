"""Регрессии маскирования: короткий секрет не должен портить команды.

Секрет `len_pswd: "1"` при глобальном `mask_output` превращал
`@kvadra_1A` в `@kvadra_{{len_pswd}}A`, а `2>&1` — в `2>&{{len_pswd}}`.
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from server import runtime
from server.router.policy import SessionStats
from server.router.secrets import SecretVault
from server.runtime import BypassState, ctx, execute, rec_view
from server.state.runner import ExecRecord, ExecRunner
from server.state.store import ApprovalStore


def _vault(tmp_path, body: str) -> SecretVault:
    path = tmp_path / "secrets.yaml"
    path.write_text("secrets:\n" + body, encoding="utf-8")
    return SecretVault(path)


@pytest.fixture()
def short_vault(tmp_path):
    return _vault(tmp_path, '  len_pswd: "1"\n')


# =========================================================== mask_output

def test_short_numeric_secret_does_not_corrupt_identifiers(short_vault):
    text = "@kvadra_1A uname -a 2>&1 | head -1; echo 1"
    assert short_vault.mask_output(text) == text


def test_short_numeric_secret_masks_key_value(short_vault):
    assert (short_vault.mask_output("len_pswd: 1")
            == "len_pswd: {{len_pswd}}")
    assert (short_vault.mask_output('"len_pswd": "1"')
            == '"len_pswd": "{{len_pswd}}"')


def test_used_short_secret_does_not_corrupt_target_name(short_vault):
    # Даже когда секрет реально подставлен, маскируется только его значение,
    # а не цифра в имени цели или в `2>&1`.
    assert (short_vault.mask("@kvadra_1A echo 1 2>&1", {"len_pswd"})
            == "@kvadra_1A echo {{len_pswd}} 2>&1")


def test_numeric_secret_does_not_mask_standalone_timestamp(tmp_path):
    vault = _vault(tmp_path, '  pin: "20261110"\n')
    assert vault.mask_output("20261110") == "20261110"
    assert vault.mask_output("pin=20261110") == "pin={{pin}}"


def test_medium_secret_uses_identifier_boundaries(tmp_path):
    vault = _vault(tmp_path, '  short: "ab12"\n')
    assert (vault.mask_output("ab12 and ab123")
            == "{{short}} and ab123")


def test_long_secret_still_masks_adjacent_text(tmp_path):
    vault = _vault(tmp_path, '  long: "Pa$$w0rd1"\n')
    assert "Pa$$w0rd1" not in vault.mask_output("xPa$$w0rd1y.")
    assert "{{long}}" in vault.mask_output("xPa$$w0rd1y.")


# ============================================================= rec_view

def test_rec_view_command_keeps_target_name(short_vault):
    rec = SimpleNamespace(
        id="cmd_0123456789",
        command="@kvadra_1A uname -a 2>&1",
        state="DONE", exit_code=0, prompt_hint=None,
        output_tail="len_pswd: 1",
        created=1.0, finished=2.0, used_aliases=set(),
    )
    view = rec_view(rec, short_vault)

    assert view["command"] == "@kvadra_1A uname -a 2>&1"
    assert view["output_tail"] == "len_pswd: {{len_pswd}}"


# ============================================================== execute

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


class _Session:
    def is_alive(self) -> bool:
        return True


class _Runner:
    def __init__(self, rec):
        self.records = {rec.id: rec}
        self.current_id = rec.id
        self.started_raw = None

    def busy(self) -> bool:
        return False

    def start(self, command, raw="", used_aliases=None):
        self.started_raw = raw
        rec = self.records[self.current_id]
        rec.command = command
        rec.raw = raw
        rec.used_aliases = used_aliases or set()
        return rec.id


def test_execute_history_keeps_target_name(short_vault, monkeypatch):
    raw = "@kvadra_1A uname -a 2>&1"
    rec = SimpleNamespace(
        id="cmd_0123456789", command="uname -a 2>&1", raw=raw,
        state="DONE", exit_code=0, prompt_hint=None,
        output_tail="len_pswd: 1", created=time.time(), finished=None,
        used_aliases=set(),
    )
    runner = _Runner(rec)
    history = _History()

    monkeypatch.setattr(ctx, "paused", False, raising=False)
    monkeypatch.setattr(ctx, "vault", short_vault, raising=False)
    monkeypatch.setattr(ctx, "runner", runner, raising=False)
    monkeypatch.setattr(ctx, "session", _Session(), raising=False)
    monkeypatch.setattr(ctx, "journal", _Journal(), raising=False)
    monkeypatch.setattr(ctx, "history", history, raising=False)
    monkeypatch.setattr(ctx, "stats", SessionStats(), raising=False)
    monkeypatch.setattr(ctx, "bypass", BypassState(), raising=False)
    monkeypatch.setattr(ctx, "exec_done_published", set(), raising=False)

    item = SimpleNamespace(
        target_name="kvadra_1A", tier="read_only", action="auto",
        rule="test", rewritten="ssh root@example 'uname -a 2>&1'",
    )
    view = asyncio.run(execute(raw, item, approved=True))

    assert runner.started_raw == raw
    assert history.records[0]["raw"] == raw
    assert view["command"] == item.rewritten
    assert view["output_tail"] == "len_pswd: {{len_pswd}}"


# ======================================================== runner output

class _Capture:
    def __init__(self, text: str):
        self.text = text

    def since(self, pos: int) -> str:
        return self.text[pos:]

    def __len__(self) -> int:
        return len(self.text)


class _OutputSession:
    def __init__(self, text: str):
        self.capture = _Capture(text)

    def is_alive(self) -> bool:
        return True


def test_runner_output_uses_output_mask_fn(short_vault):
    nonce = "0123456789abcdef"
    text = "len_pswd: 1\r\n__RDY_" + nonce + "_0__\r\n"
    runner = ExecRunner(
        _OutputSession(text), {}, _Journal(),
        mask_fn=short_vault.mask,
        output_mask_fn=short_vault.mask_output,
    )
    rec = ExecRecord(id="cmd_0123456789",
                     command="@kvadra_1A uname -a", nonce=nonce)
    runner.records[rec.id] = rec

    runner._finish(rec, "DONE", 30)

    assert rec.output_tail == "len_pswd: {{len_pswd}}"


# ====================================================== approval store

def test_approval_view_keeps_target_with_scoped_mask(short_vault):
    store = ApprovalStore(mask_fn=short_vault.mask)
    store.add("@kvadra_1A uname -a 2>&1", None)

    row = store.view()[0]

    assert row["raw"] == "@kvadra_1A uname -a 2>&1"
