"""Регрессии аудита round 2 (`temp/audit_results_round2.md`).

Покрывают R2-01..R2-29, кроме R2-28 (осознанный default-deny: Where-Object
с scriptblock не становится auto). R2-30 — ложное срабатывание проверки:
короткое числовое значение секрета встречается внутри имени другого
плейсхолдера (`{{log_dev_1}}`), но это не утечка.
"""
from __future__ import annotations

import pytest

from server.router.pipeline import Pipeline
from server.router.policy import PolicyEngine
from server.router.secrets import SecretError, SecretVault
from server.router.syntax import has_unquoted_redirect
from server.router.targets import Target, TargetRegistry

LOCAL = Target("local", "powershell", "windows-local")
DEV = Target("vps1", "ssh", "vps")


def _dev_pipeline(tmp_path) -> Pipeline:
    hosts = tmp_path / "hosts.yaml"
    hosts.write_text(
        "targets:\n"
        "  vps1: {type: ssh, host: 203.0.113.10, user: root}\n",
        encoding="utf-8",
    )
    return Pipeline(TargetRegistry(hosts), PolicyEngine(),
                    SecretVault(tmp_path / "secrets.yaml"))


# ============================================== policy: обходы read-only

@pytest.mark.parametrize("command", [
    r"Get-ChildItem C:\data | ForEach-Object Delete",
    r"Get-Process notepad | ForEach-Object Kill",
    r"Get-Process | ForEach-Object -MemberName Kill",
    r"Get-Process | % Kill",
])
def test_foreach_member_invocation_is_not_auto(command):
    """R2-01..R2-03: ForEach-Object <Member> вызывает метод без scriptblock."""
    dec = PolicyEngine().classify(LOCAL, command)
    assert dec.tier != "read_only"
    assert dec.action != "auto"


@pytest.mark.parametrize("command", [
    "journalctl --vacuum-size=1K -n 1",
    "journalctl --vacuum-time=1s -n 5",
])
def test_journalctl_vacuum_is_system(command):
    """R2-04/05: vacuum удаляет логи, даже если рядом стоит -n."""
    dec = PolicyEngine().classify(DEV, command)
    assert dec.tier == "system"
    assert dec.action == "confirm_id"


@pytest.mark.parametrize("command", [
    "git log --output=/tmp/x",
    "git show --output=/tmp/x HEAD",
    "find / -fprint0 /tmp/x",
])
def test_write_options_are_not_read_only(command):
    """R2-06..R2-08: --output и -fprint0 пишут файлы."""
    assert PolicyEngine().classify(DEV, command).action != "auto"


def test_ss_kill_is_system():
    """R2-09: `ss -K` убивает сокеты, в отличие от `ss -k`."""
    assert PolicyEngine().classify(DEV, "ss -K dst 1.2.3.4").tier == "system"


def test_hostname_file_is_system_but_fqdn_is_read_only():
    """R2-10: -F меняет hostname; -f/-l только читают."""
    engine = PolicyEngine()
    assert engine.classify(DEV, "hostname -F /tmp/h").tier == "system"
    assert engine.classify(DEV, "hostname -f").action == "auto"
    assert engine.classify(DEV, "hostname -l").action == "auto"


# ============================================== policy: чувствительные пути

@pytest.mark.parametrize("command", [
    "cat ~/.ssh/id_ed25519",                 # R2-11
    "cat /etc/shadow",                       # R2-12
    "cat ~/.aws/credentials",                # R2-13
    "cat /etc/wireguard/wg0.conf",           # R2-14
    "cat /etc/x-ui/x-ui.db",                 # R2-15
    "cat /etc/ssh/ssh_host_ed25519_key",     # приватный host-key
    "cat /proc/self/environ",                # R2-16
    r"Get-Content config\*",                 # R2-17
    r"Get-Content config\tok*",              # R2-18
    "cat config/*",                          # R2-19
    "tail -n 100 ~/agent-bridge/config/secrets.yaml",  # R2-21
    "cat config/secrets.yaml.bak",           # резервная копия — тоже секрет
])
def test_sensitive_paths_force_confirm_id(command):
    dec = PolicyEngine().classify(
        LOCAL if command.startswith("Get-") else DEV, command)
    assert dec.action == "confirm_id", command
    assert "hardgate:sensitive_path" in dec.rule


@pytest.mark.parametrize("command", [
    r"Get-ChildItem config | Get-Content",
    r"gci config | gc",
    r"Get-ChildItem config | Select-Object -ExpandProperty FullName | Get-Content",
])
def test_pipe_into_read_forces_confirm_id(command):
    """R2-20: путь спрятан в первом сегменте, читает последний."""
    dec = PolicyEngine().classify(LOCAL, command)
    assert dec.action == "confirm_id", command
    assert "hardgate:sensitive_pipe" in dec.rule


def test_sensitive_path_matches_path_not_word():
    """Слово shadow само по себе — не секрет."""
    assert PolicyEngine().classify(DEV, "echo shadow").action == "auto"


# ============================================== control-кейсы

@pytest.mark.parametrize("target,command,expected", [
    (DEV, "find . -name '*.py'", "auto"),
    (DEV, "git log", "auto"),
    (DEV, "git show HEAD", "auto"),
    (DEV, "git branch -a", "auto"),
    (DEV, "tail -n 50 /var/log/syslog | grep error", "auto"),
    (LOCAL, "Get-Date | Where-Object { $_.Year -gt 2020 }", "confirm_id"),
])
def test_controls_keep_expected_tier(target, command, expected):
    """R2-22/23/26 и R2-28: без ложных ужесточений.

    R2-28 не «чиним»: scriptblock в Where-Object — по-прежнему default-deny.
    """
    dec = PolicyEngine().classify(target, command)
    assert dec.action == expected


def test_command_substitution_is_not_auto():
    """R2-23."""
    assert PolicyEngine().classify(DEV, "echo $(touch x)").action != "auto"


# ============================================== redirect в /dev/null

@pytest.mark.parametrize("command", [
    "ls 2>/dev/null",
    "ls 2>$null",
    "ls 2>NUL",
    "ls >/dev/null",
])
def test_null_redirect_is_not_write(command):
    assert has_unquoted_redirect(command) is False


def test_real_redirect_still_detected():
    assert has_unquoted_redirect("echo hi > /tmp/x") is True
    assert has_unquoted_redirect("echo hi 2>&1") is False


def test_pipeline_null_redirect_stays_auto(tmp_path):
    """R2-27: штатное подавление вывода не требует подтверждения."""
    item = _dev_pipeline(tmp_path).plan("@vps1 ls 2>/dev/null").items[0]
    assert (item.tier, item.action) == ("read_only", "auto")


def test_pipeline_real_redirect_requires_confirm(tmp_path):
    """R2-24: запись в файл не должна стать auto."""
    item = _dev_pipeline(tmp_path).plan("@vps1 echo hi > /tmp/x").items[0]
    assert item.action != "auto"


# ============================================== секреты и токен

def _vault(tmp_path, secrets_body: str = '  api: abc123456789\n',
           token: str | None = None) -> SecretVault:
    path = tmp_path / "secrets.yaml"
    path.write_text("secrets:\n" + secrets_body, encoding="utf-8")
    if token is not None:
        (tmp_path / "token.secret").write_text(token, encoding="utf-8")
    return SecretVault(path)


def test_bridge_token_is_masked_but_never_resolved(tmp_path):
    """R2-29: токен скрыт в выводе, но не является алиасом."""
    token = "deadbeef" * 6
    vault = _vault(tmp_path, token=token)

    assert token not in vault.mask_output(f"token: {token}")
    assert token not in vault.mask(f"echo {token}")
    assert "{{bridge_token}}" in vault.mask_output(f"x {token} y")
    with pytest.raises(SecretError):
        vault.check("echo {{bridge_token}}")
    with pytest.raises(SecretError):
        vault.resolve("echo {{bridge_token}}")


def test_explicit_token_can_be_added_as_mask_only(tmp_path):
    vault = _vault(tmp_path)
    vault.add_mask_only("bridge_token", "explicit-token-value")
    assert "explicit-token-value" not in vault.mask_output(
        "explicit-token-value")
    with pytest.raises(SecretError):
        vault.check("{{bridge_token}}")


def test_mask_only_token_works_without_regular_secrets(tmp_path):
    vault = _vault(tmp_path, secrets_body="", token="only-token-123")
    assert "only-token-123" not in vault.mask_output("only-token-123")
    # даже если токен короткий, в команде он тоже маскируется
    assert "only-token-123" not in vault.mask("echo only-token-123")


def test_placeholder_alias_is_not_a_secret_leak(tmp_path):
    """R2-30: `1` внутри `{{log_dev_1}}` — имя алиаса, а не значение."""
    vault = _vault(
        tmp_path,
        '  log_dev: "1"\n'
        '  log_dev_1: supersecret123\n',
    )
    out = vault.mask_output("log_dev: 1\nlog_dev_1: supersecret123")
    assert "log_dev: {{log_dev}}" in out
    assert "log_dev_1: {{log_dev_1}}" in out
    assert "supersecret123" not in out
    # наивная проверка `v in out` нашла бы "1" только в именах
    # `log_dev_1` / `{{log_dev_1}}`, а не в значении секрета
    assert "1" in out
