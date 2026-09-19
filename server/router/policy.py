"""Tier-классификатор с default-deny + матрица (scope, tag, target) × tier → action.

Ключевой принцип: НЕРАСПОЗНАННАЯ команда не может быть auto. Порядок проверки
паттернов: destructive → system → read_only; всё остальное — fallback
reversible (что и есть default-deny).

tier классифицируется по САМОЙ команде (inner), не по rewritten: read_only-
паттерны заякорены на ^, ssh-обёртка сломала бы их. Скоуп цели влияет на
action через матрицу. Overlay по тегам может только повышать строгость
(auto < confirm < confirm_id).
"""

from __future__ import annotations
import re
import time
from dataclasses import dataclass
from server.router.targets import Target

_RANK = {"auto": 0, "confirm": 1, "confirm_id": 2}

DEFAULT_MATRIX = {
    "vps": {"read_only": "auto", "reversible": "confirm", "destructive": "confirm_id", "system": "confirm_id"},
    "windows-local": {"read_only": "auto", "reversible": "confirm_id", "destructive": "confirm_id", "system": "confirm_id"},
    "files": {"read_only": "auto", "reversible": "confirm", "destructive": "confirm_id", "system": "confirm_id"},
}

DEFAULT_TAG_OVERLAYS = {
    "prod": {"reversible": "confirm_id", "destructive": "confirm_id", "system": "confirm_id"},
}

DEFAULT_DESTRUCTIVE = [
    r"\brm\s+-[a-zA-Z]*[rf]", r"\bdd\s", r"\bmkfs(\.\w+)?\b",
    r"\bufw\s+(enable|reset|disable|delete|flush)\b",
    r"\b(reboot|shutdown|poweroff|halt)\b",
    r"\b(useradd|adduser|userdel|usermod|deluser|groupdel|passwd)\b",
    r"\bchmod\s+-R\b|\bchown\s+-R\b", r"\bhistory\s+-c\b",
    r"\bssh-keygen\b|\bssh-copy-id\b",
    r"\bdocker\s+(system\s+prune|rmi|rm\b|volume\s+rm)\b",
    r"\b(kill|pkill|killall)\b", r"\btruncate\s",
    r"Remove-Item\b[^|;&]*-Recurse", r"\bClear-(EventLog|History)\b",
    r"\bdiskpart\b|\bformat(\.com)?\b",
    r"\bgit\s+(push\s+--force|reset\s+--hard)\b",
    r"\bapt(-get)?\s+(remove|purge|autoremove)\b|\bdpkg\s+(-r|-P)\b",
]

DEFAULT_SYSTEM = [
    r"\bsudo\b|\bgsudo\b|\bdoas\b",
    r"\breg\s+(add|delete|import|restore|load)\b",
    r"\bnetsh\b|\bsc(\.exe)?\s+(config|start|stop|delete|create)\b",
    r"\b(Set|Restart|Stop|New|Remove)-Service\b",
    r"\bSet-(ItemProperty|MpPreference|ExecutionPolicy)\b",
    r"\b(Enable|Disable)-\w+", r"\b(New|Remove|Set)-Net\w+",
    r"\b(Register|Unregister)-ScheduledTask\b|\bschtasks\b",
    r"\bAdd-MpPreference\b|\bbcdedit\b",
]

DEFAULT_READ_ONLY = [
    r"^(Get-|Test-|Measure-|Select-|Sort-|Where-|ForEach-|ConvertTo-|ConvertFrom-|Out-String|Compare-Object)\b",
    r"^(ls|dir|cat|head|tail|df|du|free|ps\b|id|whoami|uname|hostname|uptime|pwd|date|which|type|wc|stat|file)\b",
    r"^(ufw\s+status|systemctl\s+(status|is-active|is-enabled|list-)|journalctl\s+[^|;&]*-\w*\s)",
    r"^(docker\s+(ps|images|inspect|version|info)|git\s+(status|log|diff|show|branch)|ip\s+(addr|route|link)\s+show|ss\s|netstat)",
    r"^(ping|tracepath|traceroute|dig|nslookup|host)\b",
    r"^(Test-NetConnection|Test-Connection|Resolve-DnsName|Get-NetTCPConnection|Get-NetAdapter)\b",
    r"^(echo|printf|Write-(Output|Host|Information))\b",
    r"^find\b(?!.*(\s-delete\b|\s-exec\b|\s-ok\b))",
]

@dataclass(frozen=True)
class Decision:
    tier: str      # read_only | reversible | destructive | system
    action: str    # auto | confirm | confirm_id
    rule: str

class PolicyEngine:
    def __init__(self, cfg: dict | None = None):
        cfg = cfg or {}
        c = cfg.get("classification") or {}
        self.rx_destructive = [re.compile(p, re.I) for p in c.get("destructive", DEFAULT_DESTRUCTIVE)]
        self.rx_system = [re.compile(p, re.I) for p in c.get("system", DEFAULT_SYSTEM)]
        self.rx_read_only = [re.compile(p, re.I) for p in c.get("read_only", DEFAULT_READ_ONLY)]
        self.matrix = cfg.get("scopes") or DEFAULT_MATRIX
        # пользовательские оверлеи поверх дефолтных; ужесточение — в classify
        self.overlays = {**DEFAULT_TAG_OVERLAYS, **(cfg.get("tag_overlays") or {})}
        self.target_over = cfg.get("targets") or {}

    def classify(self, target: Target, command: str) -> Decision:
        if any(rx.search(command) for rx in self.rx_destructive):
            tier, rule = "destructive", "pattern:destructive"
        elif any(rx.search(command) for rx in self.rx_system):
            tier, rule = "system", "pattern:system"
        elif any(rx.search(command) for rx in self.rx_read_only):
            tier, rule = "read_only", "pattern:read_only"
        else:
            tier, rule = "reversible", "fallback:default-deny"

        action = (self.target_over.get(target.name, {}).get(tier)
                  or self.matrix.get(target.scope, {}).get(tier)
                  or "confirm_id")
        for tag in target.tags:
            ov = self.overlays.get(tag, {}).get(tier)
            if ov and _RANK.get(ov, 0) > _RANK.get(action, 0):
                action = ov
                rule += f"+overlay:{tag}"
        return Decision(tier, action, rule)

class SessionStats:
    """Информационные счётчики сессии для оператора:
    total / errors / repeats. НИЧЕГО не останавливает —
    оценку пробуксовки и остановку делает только оператор."""
    def __init__(self):
        self.total = 0
        self.errors = 0
        self.repeats = 0
        self._last_raw = ""
        self.last_command_ts = None

    def record(self, raw: str, exit_code) -> None:
        self.total += 1
        if exit_code not in (0, None):
            self.errors += 1
        if raw and raw == self._last_raw:
            self.repeats += 1
        else:
            self.repeats = 0
        self._last_raw = raw
        self.last_command_ts = time.time()

    def reset(self) -> None:
        self.total = 0
        self.errors = 0
        self.repeats = 0
        self._last_raw = ""
        self.last_command_ts = None

    def view(self) -> dict:
        return {"total": self.total, "errors": self.errors,
                "repeats": self.repeats, "last_command_ts": self.last_command_ts}