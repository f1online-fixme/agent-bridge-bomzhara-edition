import pytest

from server.router.pipeline import Pipeline
from server.router.policy import PolicyEngine
from server.router.secrets import SecretError, SecretVault
from server.router.targets import ConfigError, TargetRegistry, parse_raw, rewrite

HOSTS = """
targets:
  vps1: {type: ssh, host: 203.0.113.10, user: root, port: 22, tags: [node, prod]}
  vps2: {type: ssh, host: 198.51.100.7, user: root, port: 22, tags: [node, dev]}
"""


def test_resolve_tags_and_scopes(tmp_path):
    reg = TargetRegistry(_write(tmp_path, "hosts.yaml", HOSTS))
    assert [t.name for t in reg.resolve("all")] == ["vps1", "vps2"]
    assert [t.name for t in reg.resolve("all:node")] == ["vps1", "vps2"]   # тег в HOSTS — 'node'
    assert [t.name for t in reg.resolve("all:prod")] == ["vps1"]
    assert [t.name for t in reg.resolve("all:vps")] == ["vps1", "vps2"]


def test_default_deny_unknown(tmp_path):
    """Нераспознанное не может быть auto — суть default-deny.
    vps2 (dev) показывает чистое правило скоупа; vps1 (prod) — поверх оверлей."""
    p = make_pipeline(tmp_path)
    plan = p.plan("@vps2 someobscureutility --do-things")
    assert plan.items[0].tier == "reversible"
    assert plan.items[0].action == "confirm"
    assert p.plan("@vps1 someobscureutility --do-things").items[0].action == "confirm_id"


def test_local_stricter_than_vps(tmp_path):
    p = make_pipeline(tmp_path)
    assert p.plan("@vps2 touch /tmp/x").items[0].action == "confirm"      # dev: базовое правило
    assert p.plan("@vps1 touch /tmp/x").items[0].action == "confirm_id"   # prod: оверлей
    assert p.plan("@local New-Item C:\\temp\\x").items[0].action == "confirm_id"  # локальная матрица


def make_pipeline(tmp_path, hosts=HOSTS, secrets=None):
    hp = tmp_path / "hosts.yaml"
    hp.write_text(hosts, encoding="utf-8")
    vp = tmp_path / "secrets.yaml"
    if secrets:
        vp.write_text(secrets, encoding="utf-8")
    reg = TargetRegistry(hp)
    return Pipeline(reg, PolicyEngine(), SecretVault(vp))


def test_parse_raw():
    assert parse_raw("@vps1 ufw status") == ("vps1", "ufw status")
    assert parse_raw("Get-Date") == ("local", "Get-Date")
    assert parse_raw("@all apt update") == ("all", "apt update")


def _write(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def test_rewrite_escaping():
    t = TargetRegistry().resolve("local")[0]
    assert rewrite(t, "x") == "x"  # local — без обёртки
    import yaml as _y
    vps = _y.safe_load(HOSTS)["targets"]["vps1"]
    from server.router.targets import _make_target
    t2 = _make_target("vps1", vps)
    rw = rewrite(t2, "echo 'hi'; ls $HOME")
    assert "root@203.0.113.10" in rw
    assert "''hi''" in rw          # одинарные удвоены
    assert rw.count("'") % 2 == 0  # контейнер закрыт


def test_plan_read_only_auto(tmp_path):
    p = make_pipeline(tmp_path)
    plan = p.plan("@vps1 ufw status verbose")
    assert not plan.issues
    assert plan.items[0].action == "auto" and plan.items[0].tier == "read_only"


def test_plan_destructive_confirm_id(tmp_path):
    p = make_pipeline(tmp_path)
    plan = p.plan("@vps1 rm -rf /tmp/build")
    assert plan.items[0].action == "confirm_id"
    assert plan.items[0].tier == "destructive"


def test_overlay_prod(tmp_path):
    p = make_pipeline(tmp_path)
    assert p.plan("@vps2 touch /tmp/x").items[0].action == "confirm"      # dev
    assert p.plan("@vps1 touch /tmp/x").items[0].action == "confirm_id"   # prod overlay


def test_raw_remote_guard(tmp_path):
    p = make_pipeline(tmp_path)
    plan = p.plan("@local ssh root@10.0.0.1 'apt update'")
    assert plan.items[0].action == "confirm_id" and "raw_remote" in plan.items[0].rule


def test_redirect_not_read_only(tmp_path):
    p = make_pipeline(tmp_path)
    plan = p.plan("@local echo hello > C:\\temp\\a.txt")
    assert plan.items[0].tier != "read_only"


def test_validate_infinite_and_exit():
    from server.router.validate import validate
    assert any(i.code == "infinite" for i in validate("tail -f /var/log/syslog"))
    assert any(i.code == "exit_forbidden" for i in validate("apt update; exit 0"))
    assert validate("Get-Date") == []


def test_multiline_rejected(tmp_path):
    p = make_pipeline(tmp_path)
    assert any(i.code == "multiline" for i in p.plan("@local a\nb").issues)


def test_secrets_resolve_and_mask(tmp_path):
    vault = SecretVault(_write(tmp_path, "s.yaml",
                               'secrets:\n  tg_bot_token: "123456:AAsecretTOKEN"'))
    assert vault.resolve("echo {{ tg_bot_token }}") == "echo 123456:AAsecretTOKEN"
    assert vault.mask("token=123456:AAsecretTOKEN end") == "token={{tg_bot_token}} end"
    with pytest.raises(SecretError):
        vault.resolve("echo {{nope}}")


def test_secret_bad_value_rejected(tmp_path):
    with pytest.raises(SecretError):
        SecretVault(_write(tmp_path, "s.yaml", 'secrets:\n  bad: "a;$(rm -rf)"'))


def test_composite_command_takes_strictest_tier(tmp_path):
    """';'-цепочка не должна классифицироваться по первому безопасному
    сегменту — Remove-Item -Force не входит ни в destructive (там жёстко
    требуется -Recurse), ни в system, поэтому раньше вся команда получала
    tier=read_only только из-за 'cat' в начале строки."""
    p = make_pipeline(tmp_path)
    item = p.plan("@local cat x; Remove-Item -Force y").items[0]
    assert item.tier == "reversible"
    assert item.action == "confirm_id"   # windows-local: reversible -> confirm_id
    assert "composite" in item.rule

def test_composite_command_and_operator_takes_strictest_tier(tmp_path):
    """&& должен резаться так же, как ; — иначе цепочка 'uname -a && rm -rf X'
    классифицировалась бы целиком как read_only по первому сегменту."""
    p = make_pipeline(tmp_path)
    item = p.plan("@local uname -a && Remove-Item -Force y").items[0]
    assert item.tier == "reversible"
    assert "composite" in item.rule

def test_bypass_soft_blocks_destructive(tmp_path):
    """SOFT должен пропускать всё, КРОМЕ destructive — именно это и было
    сломано: _is_destructive_item сравнивал item.action (auto|confirm|
    confirm_id) с 'destructive', а это значение tier, не action."""
    from server.main import _bypass_allows, _is_destructive_item
    p = make_pipeline(tmp_path)
    item = p.plan("@local Remove-Item -Recurse -Force C:\\temp").items[0]
    assert item.tier == "destructive"
    assert _is_destructive_item(item) is True

def test_bypass_allows_soft_rejects_destructive_end_to_end(tmp_path):
    """Сквозная проверка _bypass_allows (не только _is_destructive_item) —
    SOFT обязан отклонять destructive и пропускать всё остальное."""
    from server.main import _bypass_allows, app
    p = make_pipeline(tmp_path)
    destructive = p.plan("@local Remove-Item -Recurse -Force C:\\temp").items[0]
    safe = p.plan("@local touch /tmp/x").items[0]   # reversible, не destructive

    app.state.bypass.on("soft", False)
    try:
        assert _bypass_allows(destructive) is False
        assert _bypass_allows(safe) is True
    finally:
        app.state.bypass.off()

def test_single_ampersand_is_also_a_separator(tmp_path):
    """Одиночный & — фоновый разделитель в POSIX-шелле (bash/ash на
    ssh-целях), не только &&. 'ls & touch /tmp/pwn' не должен
    классифицироваться целиком как read_only по первому слову 'ls'."""
    p = make_pipeline(tmp_path)
    item = p.plan("@local ls & Remove-Item -Force /tmp/pwn").items[0]
    assert item.tier != "read_only"
    assert "composite" in item.rule