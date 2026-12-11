"""Регрессии High-находок аудита.

Покрыты TC-016, TC-022, TC-031/085, TC-032/033/034, TC-106,
TC-115, TC-126, TC-150, TC-180.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

from server.router.pipeline import Pipeline
from server.router.policy import PolicyEngine
from server.router.secrets import SecretVault
from server.router.targets import TargetRegistry, _make_target
from server.state.journal import Journal
from server.state.runner import ExecRunner
from server.terminal.marker import clean_output
from server.terminal.vt import OutputCapture
from server.terminal.wrapper import build_wrapped

ROOT = Path(__file__).resolve().parents[1]

HOSTS = """
targets:
  vps1: {type: ssh, host: 10.0.0.1, user: u}
  prod1: {type: ssh, host: 10.0.0.2, user: u, tags: [prod]}
  strtag: {type: ssh, host: 10.0.0.3, user: u, tags: prod}
  mt: {type: routeros, host: 10.0.0.4, user: admin, password: p_mt}
"""


def make_pipeline(tmp_path) -> Pipeline:
    hp = tmp_path / "hosts.yaml"
    hp.write_text(HOSTS, encoding="utf-8")
    return Pipeline(TargetRegistry(hp), PolicyEngine(),
                    SecretVault(tmp_path / "secrets.yaml"))


# ---------------------------------------------------------------- policy
def test_rm_long_flags_are_destructive(tmp_path):
    p = make_pipeline(tmp_path)
    for cmd in (
        "rm --recursive --force /var/www",
        "rm --force /var/www/file",
        "rm -rf /var/www",
    ):
        item = p.plan(f"@vps1 {cmd}").items[0]
        assert (item.tier, item.action) == ("destructive", "confirm_id"), cmd


def test_rm_help_is_not_destructive(tmp_path):
    p = make_pipeline(tmp_path)
    item = p.plan("@vps1 rm --help").items[0]
    assert item.tier != "destructive"


def test_remove_item_unicode_dash_recurse_is_destructive(tmp_path):
    p = make_pipeline(tmp_path)
    for dash in ("\u2013", "\u2014"):
        cmd = f"Remove-Item C:\\x {dash}Recurse {dash}Force"
        item = p.plan(f"@local {cmd}").items[0]
        assert item.tier == "destructive", repr(cmd)


def test_soft_bypass_does_not_allow_unicode_dash_remove_item(tmp_path,
                                                             monkeypatch):
    from server.runtime import BypassState, bypass_allows, ctx

    p = make_pipeline(tmp_path)
    item = p.plan("@local Remove-Item C:\\x \u2013Recurse \u2013Force").items[0]
    monkeypatch.setattr(ctx, "registry", p.registry, raising=False)
    bp = BypassState()
    bp.on("soft", False)
    monkeypatch.setattr(ctx, "bypass", bp, raising=False)

    assert bypass_allows(item) is False


def test_routeros_mutating_methods_require_pin(tmp_path):
    p = make_pipeline(tmp_path)
    commands = (
        "-X DELETE /ip/firewall/filter/*1",
        """-X PATCH -d '{"disabled":"true"}' /interface/ether1""",
        """-X PUT -d '{"name":"x","group":"full"}' /user""",
    )
    for cmd in commands:
        item = p.plan(f"@mt {cmd}").items[0]
        assert item.tier == "system", cmd
        assert item.action == "confirm_id", cmd


# ---------------------------------------------------------------- targets
def test_tags_string_is_one_tag():
    t = _make_target("t1", {"type": "ssh", "host": "h", "tags": "prod"})
    assert t.tags == ("prod",)


def test_tags_string_enables_prod_overlay(tmp_path):
    p = make_pipeline(tmp_path)
    item = p.plan("@strtag touch /tmp/x").items[0]
    assert item.action == "confirm_id"
    assert "overlay:prod" in item.rule


# ---------------------------------------------------------------- output
def test_clean_output_keeps_source_lines_with_wrapper_names():
    piece = (
        '    "$__eap = $ErrorActionPreference; '
        "$ErrorActionPreference = 'Stop'; \"\n"
        '    "$__bridge_ok = $true; "\n'
    )
    out = clean_output(piece, "Get-Content wrapper.py", "a" * 16)
    assert len(out) == 2
    assert "__eap" in out[0]
    assert "__bridge_ok" in out[1]


def test_build_wrapped_normalizes_typographic_apostrophes():
    w = build_wrapped("echo \"it\u2019s\"", "a" * 16)
    for ch in "\u2018\u2019\u201a\u201b":
        assert w.count(ch) % 2 == 0
    assert "it''s" in w
    # ASCII-апостроф по-прежнему удваивается.
    assert "''x''" in build_wrapped("echo 'x'", "a" * 16)


# ---------------------------------------------------------------- runner
class FakeSession:
    def __init__(self):
        self.capture = OutputCapture()
        self.writes: list[str] = []
        self.proc = SimpleNamespace(pid=None)

    def write(self, s: str) -> None:
        self.writes.append(s)

    def is_alive(self) -> bool:
        return True

    def quiet_seconds(self) -> float:
        return 0.0


def test_hard_timeout_sends_ctrl_c(tmp_path, monkeypatch):
    import server.state.runner as runner_mod

    # Не даём таймеру kill_children запускать реальный powershell.
    class _NoopTimer:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            pass

    monkeypatch.setattr(runner_mod.threading, "Timer", _NoopTimer)

    cfg = {"terminal": {"hard_timeout": 0.2, "quiet_timeout": 3.0},
           "output": {"tail_lines": 40}}
    s = FakeSession()
    r = ExecRunner(s, cfg, Journal(tmp_path / "logs"))
    eid = r.start("ping -t 1.1.1.1")

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and r.records[eid].state == "RUNNING":
        time.sleep(0.05)

    assert r.records[eid].state == "TIMEOUT"
    assert any("\x03" in w for w in s.writes)

    events = [json.loads(line) for line in
              (tmp_path / "logs" / "journal.jsonl").read_text(
                  encoding="utf-8").splitlines() if line.strip()]
    assert any(e.get("event") == "ctrl_c"
               and e.get("reason") == "hard_timeout" for e in events)


# ---------------------------------------------------------------- watchdog
def test_watchdog_reads_token_from_secret_file():
    wd = (ROOT / "scripts" / "watchdog.ps1").read_text(encoding="utf-8-sig")
    assert "dev-token-1" not in wd
    assert "token.secret" in wd
    assert "Get-Content $tokenFile" in wd
