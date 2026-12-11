"""Регрессии: имена целей и алиасы секретов с заглавными буквами.

`@kvadra_1A` раньше обрезался regex'ом до `kvadra_1`, остаток `A ...`
уходил в команду, и сервер отвечал `unknown_target: @kvadra_1`.
"""
from __future__ import annotations

import pytest

from server.router.pipeline import Pipeline
from server.router.policy import PolicyEngine
from server.router.secrets import SecretVault
from server.router.targets import (
    TargetRegistry, UnknownSelector, parse_raw,
)

HOSTS = r"""
targets:
  kvadra_1A:
    type: ssh
    host: 192.168.88.189
    user: linux
    port: 22
    password: kvadra_1A_pswd
    tags: [dev]
    identity: 'C:\Users\HP\.ssh\kvadra_1A_ed25519'
"""

AMBIGUOUS = r"""
targets:
  foo: {type: ssh, host: 203.0.113.10, user: root, port: 22}
  Foo: {type: ssh, host: 203.0.113.11, user: root, port: 22}
"""

RAW = ("@kvadra_1A uname -a; echo '---'; "
       "lsblk -o NAME,SIZE,FSTYPE,LABEL,MOUNTPOINT")


def _registry(tmp_path, text: str = HOSTS) -> TargetRegistry:
    path = tmp_path / "hosts.yaml"
    path.write_text(text, encoding="utf-8")
    return TargetRegistry(path)


def test_parse_raw_keeps_uppercase_target(tmp_path):
    assert parse_raw(RAW) == (
        "kvadra_1A",
        "uname -a; echo '---'; lsblk -o NAME,SIZE,FSTYPE,LABEL,MOUNTPOINT",
    )


def test_parse_raw_does_not_truncate_unknown_selector():
    assert parse_raw("@target-name cmd") == ("target-name", "cmd")


def test_registry_accepts_uppercase_target_and_password_alias(tmp_path):
    reg = _registry(tmp_path)
    target = reg.resolve("kvadra_1A")[0]
    assert target.name == "kvadra_1A"
    assert target.password_alias == "kvadra_1A_pswd"


def test_registry_resolves_case_insensitively(tmp_path):
    reg = _registry(tmp_path)
    assert reg.resolve("kvadra_1a")[0].name == "kvadra_1A"
    assert reg.resolve("KVADRA_1A")[0].name == "kvadra_1A"


def test_registry_does_not_guess_ambiguous_case(tmp_path):
    reg = _registry(tmp_path, AMBIGUOUS)
    assert reg.resolve("foo")[0].name == "foo"
    assert reg.resolve("Foo")[0].name == "Foo"
    with pytest.raises(UnknownSelector):
        reg.resolve("FOO")


def test_unknown_target_reports_full_selector(tmp_path):
    reg = _registry(tmp_path)
    pipeline = Pipeline(reg, PolicyEngine(),
                        SecretVault(tmp_path / "secrets.yaml"))
    plan = pipeline.plan("@kvadra_1B uname -a")

    assert [i.code for i in plan.issues] == ["unknown_target"]
    assert "kvadra_1B" in plan.issues[0].message


def test_pipeline_plans_uppercase_target_read_only(tmp_path):
    reg = _registry(tmp_path)
    pipeline = Pipeline(reg, PolicyEngine(),
                        SecretVault(tmp_path / "secrets.yaml"))
    plan = pipeline.plan(RAW)

    assert plan.issues == []
    item = plan.items[0]
    assert item.target_name == "kvadra_1A"
    assert item.tier == "read_only"
    assert item.action == "auto"


def test_uppercase_secret_alias_resolves_and_masks(tmp_path):
    path = tmp_path / "secrets.yaml"
    path.write_text(
        'secrets:\n  kvadra_1A_pswd: "FakePass1"\n',
        encoding="utf-8",
    )
    vault = SecretVault(path)

    resolved, used = vault.resolve("echo {{kvadra_1A_pswd}}")
    assert resolved == "echo FakePass1"
    assert used == {"kvadra_1A_pswd"}
    assert vault.mask_output("FakePass1") == "{{kvadra_1A_pswd}}"
