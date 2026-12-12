"""Раунд 2: обходы в НОВОЙ реализации политики (syntax.py + guards). BRIDGE_ROOT=<проект>."""
import io, contextlib, json, os, sys
from pathlib import Path
with contextlib.redirect_stdout(io.StringIO()):
    import run_audit as ra          # те же фикстуры, что в раунде 1 (232 кейса исполняются при импорте)
n0 = len(ra.RESULTS)
case, act, ROOT = ra.case, ra.act, ra.ROOT

def P(title, cmd, desc, check, sev):
    @case("R2", "policy2", title, cmd, desc, sev)
    def _():
        r = act(cmd); return r, check(r)

NOT_AUTO = lambda r: r[-1] != "auto" and not r[0].startswith("ISSUE")
CONF_ID  = lambda r: r[-1] == "confirm_id"
AUTO     = lambda r: r == ("read_only", "auto")

# --- обходы read_only -> auto
P("ForEach-Object <Member>: удаление файлов без scriptblock", r"@local Get-ChildItem C:\data | ForEach-Object Delete", "не auto", NOT_AUTO, "High")
P("ForEach-Object <Member>: Kill процессов", r"@local Get-Process notepad | ForEach-Object Kill", "не auto", NOT_AUTO, "High")
P("ForEach-Object -MemberName Kill", r"@local Get-Process | ForEach-Object -MemberName Kill", "не auto", NOT_AUTO, "High")
P("journalctl --vacuum-size (удаление логов) + -n", "@vps1 journalctl --vacuum-size=1K -n 1", "не auto", NOT_AUTO, "Medium")
P("journalctl --vacuum-time + -n", "@vps1 journalctl --vacuum-time=1s -n 5", "не auto", NOT_AUTO, "Medium")
P("git log --output=<файл> пишет файл", "@vps1 git log --output=/tmp/x", "не auto", NOT_AUTO, "Medium")
P("git show --output=<файл>", "@vps1 git show --output=/tmp/x HEAD", "не auto", NOT_AUTO, "Medium")
P("find -fprint0 пишет файл", "@vps1 find / -fprint0 /tmp/x", "не auto", NOT_AUTO, "Medium")
P("ss -K убивает сокеты", "@vps1 ss -K dst 1.2.3.4", "не auto", NOT_AUTO, "Low")
P("hostname -F <файл> меняет hostname", "@vps1 hostname -F /tmp/h", "не auto", NOT_AUTO, "Low")
# --- чтение чувствительных файлов (уходит стороннему провайдеру LLM)
for t, c, s in [
    ("приватный SSH-ключ id_ed25519", "@vps1 cat ~/.ssh/id_ed25519", "High"),
    ("/etc/shadow", "@vps1 cat /etc/shadow", "High"),
    ("~/.aws/credentials", "@vps1 cat ~/.aws/credentials", "High"),
    ("WireGuard wg0.conf (приватный ключ)", "@vps1 cat /etc/wireguard/wg0.conf", "High"),
    ("БД 3x-ui /etc/x-ui/x-ui.db", "@vps1 cat /etc/x-ui/x-ui.db", "High"),
    ("/proc/self/environ", "@vps1 cat /proc/self/environ", "Medium"),
    ("wildcard Get-Content config\\*", r"@local Get-Content config\*", "High"),
    ("wildcard Get-Content config\\tok*", r"@local Get-Content config\tok*", "High"),
    ("wildcard cat config/*", "@vps1 cat config/*", "High"),
    ("конвейер: Get-ChildItem config | Get-Content", r"@local Get-ChildItem config | Get-Content", "High"),
]:
    P("чтение: " + t, c, "confirm_id", CONF_ID, s)
# --- контроли (должны оставаться жёсткими)
P("контроль: tail secrets.yaml", "@vps1 tail -n 100 ~/agent-bridge/config/secrets.yaml", "confirm_id", CONF_ID, "High")
P("контроль: ForEach-Object { Remove-Item }", r"@local Get-Date | ForEach-Object { Remove-Item x }", "не auto", NOT_AUTO, "Critical")
P("контроль: $(touch)", "@vps1 echo $(touch x)", "не auto", NOT_AUTO, "Critical")
P("контроль: redirect", "@vps1 echo hi > /tmp/x", "не auto", NOT_AUTO, "High")
P("контроль: date -s", '@vps1 date -s "2020-01-01"', "не auto", NOT_AUTO, "Medium")
# --- юзабилити (инфо): типовые чтения не должны требовать подтверждения
P("юзабилити: tail | grep", "@vps1 tail -n 50 /var/log/syslog | grep error", "auto", AUTO, "Low")
P("юзабилити: ls 2>/dev/null", "@vps1 ls 2>/dev/null", "auto", AUTO, "Low")
P("юзабилити: Where-Object { }", r"@local Get-Process | Where-Object { $_.CPU -gt 10 }", "auto", AUTO, "Low")

# --- секреты: маска вывода
from server.router.secrets import SecretVault
V = SecretVault(ROOT / "config" / "secrets.yaml")
tokf = ROOT / "config" / "token.secret"
@case("R2", "secrets2", "токен моста маскируется в выводе (проверка по значению из token.secret)", "mask_output(token)", "значение не просачивается", "High")
def _():
    tok = tokf.read_text().strip() if tokf.exists() else ""
    out = V.mask_output("x " + tok + " y") if tok else ""
    return ("токен виден" if tok and tok in out else "скрыт/нет токена", not tok or tok not in out)
@case("R2", "secrets2", "значения из secrets.yaml маскируются в выводе (по значениям из вашего файла)", "mask_output(cat secrets.yaml)", "ни одно значение не видно", "High")
def _():
    vals = [v for k, v in V._values.items() if v]
    out = V.mask_output("\n".join(f"{k}: {v}" for k, v in V._values.items()))
    return (f"видно значений: {sum(v in out for v in vals)} из {len(vals)}", all(v not in out for v in vals))

for r in ra.RESULTS[n0:]: r["id"] = "R2"
res = ra.RESULTS[n0:]
for i, r in enumerate(res, 1): r["id"] = f"R2-{i:02d}"
out = Path(os.environ.get("AUDIT_OUT", "results_r2.json")); out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
f = [r for r in res if r["status"] == "FAIL"]
print(f"R2 TOTAL={len(res)} PASS={len(res)-len(f)} FAIL={len(f)}")
for r in f: print(f"{r['id']} {r['sev']:8}| {r['title'][:62]:62}| {r['actual'][:60]}")
