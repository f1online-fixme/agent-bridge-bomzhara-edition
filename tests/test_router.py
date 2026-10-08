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


def patch_app_state(tmp_path, monkeypatch):
    """Тестовый registry + bypass, проброшенные в app.state —
    _bypass_allows/_is_prod_target читают их оттуда, не из Pipeline.

    raising=False: в тестовом окружении lifespan не выполнялся, и
    app.state.registry мог ещё не существовать. monkeypatch с raising=False
    создаст атрибут, а в teardown удалит его — состояние приложения
    восстанавливается корректно даже для отсутствовавших атрибутов.
    """
    from server.main import app, BypassState
    hp = tmp_path / "hosts.yaml"
    hp.write_text(HOSTS, encoding="utf-8")
    reg = TargetRegistry(hp)
    monkeypatch.setattr(app.state, "registry", reg, raising=False)
    monkeypatch.setattr(app.state, "bypass", BypassState(), raising=False)
    return Pipeline(reg, PolicyEngine(), SecretVault(tmp_path / "secrets.yaml"))

    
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

def test_bypass_allows_soft_rejects_destructive_end_to_end(tmp_path, monkeypatch):
    """Сквозная проверка _bypass_allows (не только _is_destructive_item) —
    SOFT обязан отклонять destructive и пропускать всё остальное.

    app.state.bypass подменяется через monkeypatch: тест не трогает
    реальное состояние приложения, monkeypatch сам откатит подмену
    в конце теста, вне зависимости от исключений.
    """
    from server.main import _bypass_allows, app, BypassState

    bp = BypassState()
    monkeypatch.setattr(app.state, "bypass", bp)

    p = make_pipeline(tmp_path)
    destructive = p.plan("@local Remove-Item -Recurse -Force C:\\temp").items[0]
    safe = p.plan("@local touch /tmp/x").items[0]   # reversible, не destructive

    bp.on("soft", False)
    assert _bypass_allows(destructive) is False
    assert _bypass_allows(safe) is True

def test_single_ampersand_is_also_a_separator(tmp_path):
    """Одиночный & — фоновый разделитель в POSIX-шелле (bash/ash на
    ssh-целях), не только &&. 'ls & touch /tmp/pwn' не должен
    классифицироваться целиком как read_only по первому слову 'ls'."""
    p = make_pipeline(tmp_path)
    item = p.plan("@local ls & Remove-Item -Force /tmp/pwn").items[0]
    assert item.tier != "read_only"
    assert "composite" in item.rule

def test_bypass_soft_allows_system(tmp_path):
    """SOFT блокирует только destructive и prod; system (sudo, set-service)
    должен пропускаться — иначе soft фактически равен выключенному bypass."""
    from server.main import _bypass_allows, app
    p = make_pipeline(tmp_path)
    item = p.plan("@vps2 sudo systemctl restart nginx").items[0]
    assert item.tier == "system"
    app.state.bypass.on("soft", False)
    try:
        assert _bypass_allows(item) is True
    finally:
        app.state.bypass.off()


def test_bypass_prod_only_with_full_and_prod_ok(tmp_path, monkeypatch):
    from server.main import _bypass_allows, app
    p = patch_app_state(tmp_path, monkeypatch)
    item = p.plan("@vps1 ufw status").items[0]
    bp = app.state.bypass

    bp.on("soft", True);  assert _bypass_allows(item) is False
    bp.on("full", False); assert _bypass_allows(item) is False
    bp.on("full", True);  assert _bypass_allows(item) is True


def test_bare_exit_after_single_ampersand_detected():
    from server.router.validate import validate
    assert any(i.code == "exit_forbidden" for i in validate("echo hi & exit 0"))    


def test_rewrite_identity_escaping():
    import yaml as _y
    from server.router.targets import _make_target, rewrite
    spec = {"type": "ssh", "host": "1.2.3.4", "user": "root",
            "identity": "C:\\Users\\O'Brien\\key"}
    t = _make_target("vps_x", spec)
    rw = rewrite(t, "ls")
    assert "O''Brien" in rw          # удвоение кавычек
    assert rw.count("'") % 2 == 0    # контейнер закрыт


def test_make_target_rejects_bad_identity():
    from server.router.targets import _make_target, ConfigError
    import pytest
    with pytest.raises(ConfigError):
        _make_target("v", {"type": "ssh", "host": "1.2.3.4",
                           "identity": "C:\\a\r\nb"})
    with pytest.raises(ConfigError):
        _make_target("v", {"type": "ssh", "host": "1.2.3.4",
                           "identity": "C:\\a\x00b"})


def test_short_secret_masked(tmp_path):
    vault = SecretVault(_write(tmp_path, "s.yaml", 'secrets:\n  pin: "1234"'))
    assert vault.mask("code=1234 end") == "code={{pin}} end"


def test_redirect_quoting(tmp_path):
    p = make_pipeline(tmp_path)

    # 2>&1 — stderr-редирект, НЕ запись: read_only-команда остаётся read_only
    assert p.plan('@local echo hi 2>&1').items[0].tier == "read_only"

    # > внутри кавычек — данные, не запись
    assert p.plan('@local echo "a > b"').items[0].tier == "read_only"

    # >> вне кавычек — запись, поднимаем tier
    assert p.plan('@local echo hi >> C:\\temp\\a.txt').items[0].tier != "read_only"

    # неопознанная базовая команда (cmd) — reversible даже без redirect,
    # это default-deny; тест фиксирует именно это, а не «cmd — read_only»
    assert p.plan('@local cmd /c echo hi').items[0].tier == "reversible"