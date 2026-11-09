import shutil

import pytest

from server.router.pipeline import Pipeline
from server.router.policy import PolicyEngine
from server.router.secrets import SecretError, SecretVault
from server.router.targets import ConfigError, TargetRegistry, parse_raw, rewrite

HOSTS = """
targets:
  vps1: {type: ssh, host: 203.0.113.10, user: root, port: 22, tags: [node, prod]}
  vps2: {type: ssh, host: 198.51.100.7, user: root, port: 22, tags: [node, dev]}
  win1: {type: winrm, host: 192.168.1.50, user: max, password: p_win, tags: [prod]}
  mt1:  {type: routeros, host: 192.168.88.1, user: admin, password: p_mt}
  mt2:  {type: routeros, host: 192.168.88.6, user: admin, password: p_mt, protocol: http}
"""


def patch_app_state(tmp_path, monkeypatch):
    from server.runtime import ctx, BypassState
    hp = tmp_path / "hosts.yaml"
    hp.write_text(HOSTS, encoding="utf-8")
    reg = TargetRegistry(hp)
    monkeypatch.setattr(ctx, "registry", reg, raising=False)
    monkeypatch.setattr(ctx, "bypass", BypassState(), raising=False)
    return Pipeline(reg, PolicyEngine(), SecretVault(tmp_path / "secrets.yaml"))


def test_resolve_tags_and_scopes(tmp_path):
    reg = TargetRegistry(_write(tmp_path, "hosts.yaml", HOSTS))
    assert [t.name for t in reg.resolve("all")] == ["vps1", "vps2"]
    assert [t.name for t in reg.resolve("all:node")] == ["vps1", "vps2"]
    assert [t.name for t in reg.resolve("all:prod")] == ["vps1"]
    assert [t.name for t in reg.resolve("all:vps")] == ["vps1", "vps2"]


def test_default_deny_unknown(tmp_path):
    p = make_pipeline(tmp_path)
    plan = p.plan("@vps2 someobscureutility --do-things")
    assert plan.items[0].tier == "reversible"
    assert plan.items[0].action == "confirm"
    assert p.plan("@vps1 someobscureutility --do-things").items[0].action == "confirm_id"


def test_local_stricter_than_vps(tmp_path):
    p = make_pipeline(tmp_path)
    assert p.plan("@vps2 touch /tmp/x").items[0].action == "confirm"
    assert p.plan("@vps1 touch /tmp/x").items[0].action == "confirm_id"
    assert p.plan("@local New-Item C:\\temp\\x").items[0].action == "confirm_id"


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


def _mt_target(name="mt1"):
    import yaml as _y
    from server.router.targets import _make_target
    spec = _y.safe_load(HOSTS)["targets"][name]
    return _make_target(name, spec)


def test_rewrite_ssh_escaping():
    t = TargetRegistry().resolve("local")[0]
    assert rewrite(t, "x") == "x"
    import yaml as _y
    vps = _y.safe_load(HOSTS)["targets"]["vps1"]
    from server.router.targets import _make_target
    t2 = _make_target("vps1", vps)
    rw = rewrite(t2, "echo 'hi'; ls $HOME")
    assert "root@203.0.113.10" in rw
    assert "''hi''" in rw
    assert rw.count("'") % 2 == 0


def test_rewrite_winrm():
    import yaml as _y
    from server.router.targets import _make_target, rewrite
    win = _y.safe_load(HOSTS)["targets"]["win1"]
    t = _make_target("win1", win)
    rw = rewrite(t, "Get-Process")
    assert "New-PSSession -ComputerName '192.168.1.50'" in rw
    assert "-Port 5985" in rw
    assert "ConvertTo-SecureString '{{p_win}}'" in rw
    assert "Invoke-Command -Session $s" in rw
    assert "Remove-PSSession" in rw


def test_rewrite_routeros():
    from server.router.targets import rewrite
    t = _mt_target()

    # Простой GET: URL — отдельный PowerShell-литерал в одинарных кавычках
    rw1 = rewrite(t, "/system/resource")
    assert rw1 == ("curl -sk --noproxy '*' -u 'admin:{{p_mt}}' "
                   "'https://192.168.88.1/rest/system/resource'")

    # PATCH: тело и URL квотируются, Content-Type добавляется bridge'ом
    rw2 = rewrite(t, "-X PATCH -d '{\"disabled\":\"true\"}' /interface/ether1")
    expected = ("curl -sk --noproxy '*' -u 'admin:{{p_mt}}' -X PATCH "
                "-d '{\"disabled\":\"true\"}' "
                "-H 'Content-Type: application/json' "
                "'https://192.168.88.1/rest/interface/ether1'")
    assert rw2 == expected


def test_rewrite_routeros_http():
    from server.router.targets import rewrite
    t = _mt_target("mt2")
    assert t.protocol == "http"
    rw = rewrite(t, "/interface")
    assert rw == ("curl -sk --noproxy '*' -u 'admin:{{p_mt}}' "
                  "'http://192.168.88.6/rest/interface'")


def test_rewrite_routeros_patch():
    from server.router.targets import rewrite
    t = _mt_target("mt2")

    cmd = "-X PATCH -d '{\"time-zone-name\":\"Europe/Riga\"}' /system/clock"
    rw = rewrite(t, cmd)

    expected = ("curl -sk --noproxy '*' -u 'admin:{{p_mt}}' -X PATCH "
                "-d '{\"time-zone-name\":\"Europe/Riga\"}' "
                "-H 'Content-Type: application/json' "
                "'http://192.168.88.6/rest/system/clock'")
    assert rw == expected


def test_rewrite_routeros_accepts_historical_h_and_data_raw():
    """Реальные команды из журнала: -H и --data-raw должны работать."""
    from server.router.targets import rewrite
    t = _mt_target()

    cmd = ("-X PATCH -H 'content-type: application/json' --data-raw "
           "'{\"time-zone-name\":\"Europe/Riga\",\"time-zone-autodetect\":\"false\"}' "
           "/system/clock")
    rw = rewrite(t, cmd)
    assert "-X PATCH" in rw
    assert "-H 'content-type: application/json'" in rw
    assert "-d '{\"time-zone-name\":\"Europe/Riga\"," \
           "\"time-zone-autodetect\":\"false\"}'" in rw
    assert rw.endswith("'https://192.168.88.1/rest/system/clock'")


@pytest.mark.parametrize("cmd", [
    "/interface; Write-Output PWN",
    "/interface;$(Write-Output PWN)",
    "/interface`whoami`",
    "/interface | Invoke-Expression",
    "/interface > C:\\temp\\pwn.txt",
    "/interface with space",
    "/interface'quote",
    '/interface"quote',
    "/interface{script}",
    "/interface@(Write-Output PWN)",
    "/interface#comment",
    "/interface\\path",
    "/interface&Write-Output",
    "/interface?x=1&y=2; Write-Output PWN",
    "/interface?x=$(Write-Output PWN)",
])
def test_rewrite_routeros_rejects_path_injection(cmd):
    from server.router.targets import rewrite
    with pytest.raises(ConfigError):
        rewrite(_mt_target(), cmd)


@pytest.mark.parametrize("cmd", [
    "https://evil.example/collect",
    "http://169.254.169.254/latest/meta-data/",
    "ftp://evil.example/file",
])
def test_rewrite_routeros_rejects_full_url(cmd):
    from server.router.targets import rewrite
    with pytest.raises(ConfigError):
        rewrite(_mt_target(), cmd)


@pytest.mark.parametrize("cmd", [
    "-X POST -d '{\"a\":\"b\"}'; Write-Output PWN /interface",
    "-X POST -d '{\"a\":\"b\"}' /interface; Write-Output PWN",
    "-X POST -d '{\"a\":\"b\"}' /interface ; Write-Output PWN",
    "-X POST -d '{\"a\":\"b\"}' /interface | Invoke-Expression",
    "-X POST -d '{\"a\":\"b\"}' /interface > C:\\temp\\pwn.txt",
    "-X POST -d '{\"a\":\"b\"}' /interface extra",
    "-X POST -d '{\"a\":\"b\"}' /interface -X PUT",
    "-X POST -d '{\"a\":\"b\"}' -d '{\"c\":\"d\"}' /interface",
    "-H 'X-Evil: x' /interface",
    "--data-binary '{\"a\":\"b\"}' /interface",
    "-X POST -d \"{\\\"a\\\":\\\"b\\\"}\" /interface",
])
def test_rewrite_routeros_rejects_bad_grammar(cmd):
    from server.router.targets import rewrite
    with pytest.raises(ConfigError):
        rewrite(_mt_target(), cmd)


def test_rewrite_routeros_accepts_charset_header():
    from server.router.targets import rewrite
    t = _mt_target()

    rw = rewrite(t, "-X POST -H 'Content-Type: application/json; charset=utf-8' "
                    "-d '{\"a\":\"b\"}' /interface")
    assert "-H 'Content-Type: application/json; charset=utf-8'" in rw
    # второй Content-Type не добавляется
    assert rw.count("Content-Type") == 1


def test_rewrite_routeros_encodes_path_and_query():
    from server.router.targets import rewrite
    t = _mt_target()

    rw = rewrite(t, "/interface/a+b?x=1&y=2")
    assert rw == ("curl -sk --noproxy '*' -u 'admin:{{p_mt}}' "
                  "'https://192.168.88.1/rest/interface/a%2Bb?x=1&y=2'")

    rw = rewrite(t, "/interface/имя")
    assert "%D0%B8%D0%BC%D1%8F" in rw
    assert rw.endswith("'")


def test_rewrite_routeros_url_in_query_stays_on_target():
    """URL в query — данные для RouterOS, а не SSRF на чужой хост."""
    from server.router.targets import rewrite
    rw = rewrite(_mt_target(), "/interface?url=https://evil.example")
    assert rw == ("curl -sk --noproxy '*' -u 'admin:{{p_mt}}' "
                  "'https://192.168.88.1/rest/interface"
                  "?url=https:%2F%2Fevil.example'")


def test_rewrite_routeros_json_body_is_quoted():
    from server.router.targets import rewrite
    t = _mt_target()

    cmd = "-X POST -d '{\"x\":\"$(throw ''INJECTED'')\"}' /interface"
    rw = rewrite(t, cmd)
    assert rw == ("curl -sk --noproxy '*' -u 'admin:{{p_mt}}' -X POST "
                  "-d '{\"x\":\"$(throw ''INJECTED'')\"}' "
                  "-H 'Content-Type: application/json' "
                  "'https://192.168.88.1/rest/interface'")


def test_plan_routeros_valid(tmp_path):
    p = make_pipeline(tmp_path)
    plan = p.plan("@mt1 /interface")
    assert not plan.issues
    item = plan.items[0]
    assert item.rewritten == ("curl -sk --noproxy '*' -u 'admin:{{p_mt}}' "
                              "'https://192.168.88.1/rest/interface'")
    assert item.tier == "reversible"
    assert item.action == "confirm"


def test_plan_routeros_injection_rejected(tmp_path):
    p = make_pipeline(tmp_path)
    plan = p.plan("@mt1 /interface; Write-Output PWN")
    assert not plan.items
    assert any(i.code == "target_syntax" for i in plan.issues)


@pytest.mark.skipif(shutil.which("pwsh") is None,
                    reason="pwsh not installed")
def test_routeros_wrapped_body_not_executed():
    """Реальный прогон через Invoke-Expression: $() в JSON не исполняется."""
    import subprocess

    from server.router.targets import Target, rewrite
    from server.terminal.wrapper import build_wrapped, new_nonce

    t = Target(name="mt_test", type="routeros", scope="vps",
               host="127.0.0.1", user="admin", password_alias=None)
    cmd = "-X POST -d '{\"x\":\"$(throw ''INJECTED'')\"}' /interface?x=1&y=2"
    wrapped = build_wrapped(rewrite(t, cmd), new_nonce())
    p = subprocess.run(["pwsh", "-NoProfile", "-Command", wrapped],
                       capture_output=True, text=True, timeout=30)
    out = (p.stdout or "") + (p.stderr or "")
    assert "INJECTED" not in out


def test_secret_with_dollar_sign(tmp_path):
    vault = SecretVault(_write(tmp_path, "s.yaml", 'secrets:\n  psw: "Pa$$w0rd"'))
    resolved, _ = vault.resolve("echo {{psw}}")
    assert resolved == "echo Pa$$w0rd"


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


def test_routeros_reset_configuration_is_destructive(tmp_path):
    p = make_pipeline(tmp_path)
    plan = p.plan(
        "@mt1 -X POST -d '{\"no-defaults\":\"yes\"}' /system/reset-configuration")
    assert plan.items[0].tier == "destructive"
    assert plan.items[0].action == "confirm_id"


def test_routeros_backup_load_is_destructive(tmp_path):
    p = make_pipeline(tmp_path)
    plan = p.plan(
        "@mt1 -X POST -d '{\"name\":\"flash/old.backup\"}' /system/backup/load")
    assert plan.items[0].tier == "destructive"
    assert plan.items[0].action == "confirm_id"


def test_overlay_prod(tmp_path):
    p = make_pipeline(tmp_path)
    assert p.plan("@vps2 touch /tmp/x").items[0].action == "confirm"
    assert p.plan("@vps1 touch /tmp/x").items[0].action == "confirm_id"


def test_raw_remote_guard(tmp_path):
    p = make_pipeline(tmp_path)
    plan = p.plan("@local ssh root@10.0.0.1 'apt update'")
    assert plan.items[0].action == "confirm_id" and "raw_remote" in plan.items[0].rule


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
    resolved, used = vault.resolve("echo {{ tg_bot_token }}")
    assert resolved == "echo 123456:AAsecretTOKEN"
    assert used == {"tg_bot_token"}
    assert vault.mask("token=123456:AAsecretTOKEN end") == "token={{tg_bot_token}} end"
    assert vault.mask("token=123456:AAsecretTOKEN end", aliases={"tg_bot_token"}) == "token={{tg_bot_token}} end"
    assert vault.mask("token=123456:AAsecretTOKEN end", aliases={"other"}) == "token=123456:AAsecretTOKEN end"
    with pytest.raises(SecretError):
        vault.resolve("echo {{nope}}")


def test_mask_only_used_aliases(tmp_path):
    vault = SecretVault(_write(tmp_path, "s.yaml", 
        'secrets:\n  p1: "admin"\n  p2: "secret2"\n'))
    text = 'user admin logged in, pswd secret2'
    assert vault.mask(text, aliases={"p1"}) == 'user {{p1}} logged in, pswd secret2'
    assert vault.mask(text, aliases={"p2"}) == 'user admin logged in, pswd {{p2}}'
    assert vault.mask(text) == 'user {{p1}} logged in, pswd {{p2}}'


def test_secret_bad_value_rejected(tmp_path):
    with pytest.raises(SecretError):
        SecretVault(_write(tmp_path, "s.yaml", 'secrets:\n  bad: "a;$(rm -rf)"'))


def test_composite_command_takes_strictest_tier(tmp_path):
    p = make_pipeline(tmp_path)
    item = p.plan("@local cat x; Remove-Item -Force y").items[0]
    assert item.tier == "reversible"
    assert item.action == "confirm_id"
    assert "composite" in item.rule


def test_composite_command_and_operator_takes_strictest_tier(tmp_path):
    p = make_pipeline(tmp_path)
    item = p.plan("@local uname -a && Remove-Item -Force y").items[0]
    assert item.tier == "reversible"
    assert "composite" in item.rule


def test_bypass_soft_blocks_destructive(tmp_path):
    from server.runtime import bypass_allows, is_destructive_item
    p = make_pipeline(tmp_path)
    item = p.plan("@local Remove-Item -Recurse -Force C:\\temp").items[0]
    assert item.tier == "destructive"
    assert is_destructive_item(item) is True


def test_bypass_allows_soft_rejects_destructive_end_to_end(tmp_path, monkeypatch):
    from server.runtime import bypass_allows, ctx, BypassState

    bp = BypassState()
    monkeypatch.setattr(ctx, "bypass", bp, raising=False)

    p = make_pipeline(tmp_path)
    destructive = p.plan("@local Remove-Item -Recurse -Force C:\\temp").items[0]
    safe = p.plan("@local touch /tmp/x").items[0]

    bp.on("soft", False)
    assert bypass_allows(destructive) is False
    assert bypass_allows(safe) is True


def test_single_ampersand_is_also_a_separator(tmp_path):
    p = make_pipeline(tmp_path)
    item = p.plan("@local ls & Remove-Item -Force /tmp/pwn").items[0]
    assert item.tier != "read_only"
    assert "composite" in item.rule


def test_bypass_soft_allows_system(tmp_path, monkeypatch):
    from server.runtime import bypass_allows, ctx, BypassState

    hp = tmp_path / "hosts.yaml"
    hp.write_text(HOSTS, encoding="utf-8")
    reg = TargetRegistry(hp)
    monkeypatch.setattr(ctx, "registry", reg, raising=False)
    monkeypatch.setattr(ctx, "bypass", BypassState(), raising=False)

    p = Pipeline(reg, PolicyEngine(), SecretVault(tmp_path / "secrets.yaml"))
    item = p.plan("@vps2 sudo systemctl restart nginx").items[0]
    assert item.tier == "system"

    ctx.bypass.on("soft", False)
    assert bypass_allows(item) is True


def test_bypass_prod_only_with_full_and_prod_ok(tmp_path, monkeypatch):
    from server.runtime import bypass_allows, ctx
    p = patch_app_state(tmp_path, monkeypatch)
    item = p.plan("@vps1 ufw status").items[0]
    bp = ctx.bypass

    bp.on("soft", True);  assert bypass_allows(item) is False
    bp.on("full", False); assert bypass_allows(item) is False
    bp.on("full", True);  assert bypass_allows(item) is True


def test_bare_exit_after_single_ampersand_detected():
    from server.router.validate import validate
    assert any(i.code == "exit_forbidden" for i in validate("echo hi & exit 0"))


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


def test_secret_masking_respects_word_boundaries(tmp_path):
    vault = SecretVault(_write(tmp_path, "s.yaml", 'secrets:\n  pswd: "1"'))
    assert vault.mask("IP: 192.168.88.146") == "IP: 192.168.88.146"
    assert vault.mask("TrustedHosts 192.168.88.150,192.168.88.146") \
        == "TrustedHosts 192.168.88.150,192.168.88.146"
    assert vault.mask("password is '1' here") == "password is '{{pswd}}' here"


def test_redirect_quoting(tmp_path):
    p = make_pipeline(tmp_path)
    assert p.plan('@local echo hi 2>&1').items[0].tier == "read_only"
    assert p.plan('@local echo hi >&2').items[0].tier == "read_only"
    assert p.plan('@local echo "a > b"').items[0].tier == "read_only"
    assert p.plan('@local echo hi >> C:\\temp\\a.txt').items[0].tier != "read_only"
    assert p.plan('@local echo hi > C:\\temp\\a.txt').items[0].tier != "read_only"
    assert p.plan('@local echo hi 2> C:\\temp\\a.txt').items[0].tier != "read_only"
    assert p.plan('@local echo hi &> C:\\temp\\a.txt').items[0].tier != "read_only"
    assert p.plan('@local cmd /c echo hi').items[0].tier == "reversible"