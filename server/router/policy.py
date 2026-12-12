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
from functools import lru_cache
from server.router.syntax import (has_command_substitution,
                                  has_parenthesized_expression,
                                  has_unquoted_brace, split_segments)
from server.router.targets import Target

_RANK = {"auto": 0, "confirm": 1, "confirm_id": 2}

# Типографские тире/минусы не должны обходить правила: PowerShell принимает
# U+2013/U+2014 в качестве префикса параметра (`–Recurse`). Нормализация
# выполняется только для классификации, исходная команда не меняется.
_DASHES = str.maketrans({
    "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-",
    "\u2014": "-", "\u2015": "-", "\u2212": "-",
})

# Чтение этих файлов не может быть auto, даже если команда выглядит
# read-only: в них токены и пароли. Ключи/базы ищутся по имени файла,
# поэтому `echo shadow` сам по себе не срабатывает — только путь.
_SENSITIVE_PATH_RE = re.compile(
    r"(?:^|[\s'\"\\/=])(?:secrets?\.ya?ml|token\.secret|"
    r"\.env(?:\.[\w-]+)?|\.netrc|\.git-credentials|\.pgpass|"
    r"x-ui\.db|wg\d*\.conf|\.bash_history)(?![\w-])"
    r"|\bid_(?:rsa|dsa|ecdsa|ed25519)\b(?!\.pub)"
    r"|\.(?:pem|pfx|p12|kdbx|ppk|key)\b"
    r"|[\\/]\.(?:ssh|aws|kube|gnupg|docker)[\\/]"
    r"|(?:^|[\s'\"\\/])etc[\\/](?:shadow|gshadow|master\.passwd)\b"
    r"|(?:^|[\s'\"\\/])etc[\\/](?:wireguard|x-ui)[\\/]"
    r"|(?:^|[\s'\"\\/])etc[\\/]ssh[\\/]ssh_host_"
    r"|/proc/[^\s/]+/environ"
    r"|(?:^|[\s'\"\\/])(?:config|secrets?|\.ssh|\.aws)[\\/]\*"
    r"|(?:^|[\s'\"\\/])config[\\/][^\s|;&]*[*?]"
    r"|(?:^|[\s'\"\\/])(?:token|secret|tok|\.env|id_)[\w.-]*\*",
    re.I,
)

# `curl ... | bash` после split_segments превращается в два безобидных
# сегмента, поэтому проверяем исходную команду целиком.
_PIPE_SHELL_RE = re.compile(
    r"\b(?:curl|wget)\b[^|;&]*\|\s*(?:sudo\s+)?(?:ba|z|k|da)?sh\b",
    re.I,
)

# PowerShell: Get-ChildItem config | Get-Content читает содержимое файлов,
# хотя путь к секрету остался в первом сегменте. Для powershell/winrm
# учитываем алиасы (gci/ls/dir, gc/cat/type), для ssh — только cmdlet'ы.
_PIPE_READ_PS_RE = re.compile(
    r"\b(?:Get-ChildItem|gci|ls|dir)\b[^|;&]*\|"
    r"(?:[^|;&]*\|)*\s*(?:Get-Content|gc|cat|type)\b",
    re.I,
)
_PIPE_READ_RE = re.compile(
    r"\bGet-ChildItem\b[^|;&]*\|(?:[^|;&]*\|)*\s*Get-Content\b",
    re.I,
)

# ForEach-Object с «голым» именем члена (Delete, Kill) вызывает метод
# без scriptblock; даже если сегмент начинается с ForEach-, это не чтение.
_FOREACH_RE = re.compile(r"^(?:ForEach-Object|ForEach)\b|^%", re.I)

# ранжирование tier'ов ДЛЯ составной команды: при разбиении по сегментам
# берём самый строгий tier среди всех сегментов. read_only — единственный
# tier, допускающий action=auto, поэтому он должен быть самым слабым.
_TIER_RANK = {"read_only": 0, "reversible": 1, "system": 2, "destructive": 3}

def _split_segments(command: str) -> list[str]:
  """Разбиение по ; , | (и ||) и & (и &&) вне кавычек.

  Реализация вынесена в server.router.syntax: она учитывает экранирование
  кавычек (\" в POSIX, `" и удвоенные кавычки в PowerShell) и берёт
  объединение разметки обоих диалектов. Разбиение может только ужесточить
  итоговый tier, никогда не ослабить — лишний сплит не теряет уже
  найденную опасность ни в одном сегменте.

  Исключение: &1, &2, &> — часть синтаксиса redirect (stderr → stdout
  или в файл), а не разделитель команд. Без этого 'echo hi 2>&1'
  разрезалось бы на 'echo hi 2' и '1', а '1' — неопознанная команда
  → fallback reversible, что ложно поднимало tier read_only-команды."""
  return split_segments(command)

DEFAULT_MATRIX = {
    "vps": {"read_only": "auto", "reversible": "confirm", "destructive": "confirm_id", "system": "confirm_id"},
    "windows-local": {"read_only": "auto", "reversible": "confirm_id", "destructive": "confirm_id", "system": "confirm_id"},
    "files": {"read_only": "auto", "reversible": "confirm", "destructive": "confirm_id", "system": "confirm_id"},
}

DEFAULT_TAG_OVERLAYS = {
    "prod": {"reversible": "confirm_id", "destructive": "confirm_id", "system": "confirm_id"},
}

DEFAULT_DESTRUCTIVE = [
    r"\brm\s+(?:-[a-zA-Z]*[rf]\b|--(?:recursive|force|no-preserve-root)\b)",
    r"\bdd\s", r"\bmkfs(\.\w+)?\b",
    r"\bufw\s+(enable|reset|disable|delete|flush)\b",
    r"\b(reboot|shutdown|poweroff|halt)\b",
    r"\b(useradd|adduser|userdel|usermod|deluser|groupdel|passwd)\b",
    r"\bchmod\s+-R\b|\bchown\s+-R\b", r"\bhistory\s+-c\b",
    r"\bssh-keygen\b|\bssh-copy-id\b",
    r"\bdocker\s+(system\s+prune|rmi|rm\b|volume\s+rm)\b",
    r"^\s*(?:kill|pkill|killall)\b", r"\btruncate\s",
    r"Remove-Item\b[^|;&]*-Recurse", r"\bClear-(EventLog|History)\b",
    r"^\s*(?:rd|rmdir)\s+/s\b",
    r"\bdiskpart\b|\bformat(?:\.com)?(?=\s|$)",
    r"\bgit\s+(push\s+--force|reset\s+--hard)\b",
    r"\bgit\s+branch\b[^|;&]*(?:\s-[a-zA-Z]*[dDmMcCf]\b|--(?:delete|move|copy|force))\b",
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
    # Изменение системного состояния, замаскированное под read-only команду.
    r"^\s*date\s+(?:-s\b|--set\b)",
    r"^\s*hostname\s+(?!-)",
    r"\bsystemctl\s+(?:start|stop|restart|reload|try-restart|"
    r"force-reload|enable|disable|mask|unmask|kill)\b",
    r"\bcrontab\s+(?:-r\b|-e\b)",
    r"\biptables\b[^|;&]*\s(?:-F|--flush|-X|--delete-chain)\b",
    r"\b(?:curl|wget)\b[^|;&]*\|\s*(?:sudo\s+)?(?:ba|z|k|da)?sh\b",
    r"\bjournalctl\b[^|;&]*\s--(?:rotate|vacuum-\w+|flush|sync|"
    r"relinquish-var|smart-relinquish-var)\b",
    # ss -K убивает сокеты; -K чувствителен к регистру (в отличие от -k).
    r"^\s*ss\b[^|;&]*\s(?:-[a-zA-Z]*(?-i:K)\b|--kill\b)",
    # hostname -F/--file меняет имя из файла; -f (FQDN) остаётся чтением.
    r"^\s*hostname\s+(?:-(?-i:F)\b|--file\b|-b\b|--boot\b)",
    r"\b(?:Restart|Stop)-Computer\b",
]

DEFAULT_READ_ONLY = [
    r"^(Get-|Test-|Measure-|Select-|Sort-|Where-|ConvertTo-|ConvertFrom-|Out-String|Compare-Object)\b",
    r"^(ls|dir|cat|head|tail|df|du|free|ps\b|id|whoami|uname|hostname|uptime|pwd|date|which|type|wc|stat|file|lsblk)\b",
    r"^(ufw\s+status|systemctl\s+(status|is-active|is-enabled|list-)|journalctl\s+[^|;&]*-\w*\s)",
    r"^(docker\s+(ps|images|inspect|version|info)|ip\s+(addr|route|link)\s+show|ss\s|netstat)",
    r"^git\s+(?:status|log|show)\b(?![^|;&]*--output\b)",
    r"^git\s+diff\b(?![^|;&]*--output\b)",
    r"^git\s+branch(?:\s+(?:-a|-r|-v|-vv|--list|--show-current))?\s*$",
    r"^(ping|tracepath|traceroute|dig|nslookup|host)\b",
    r"^(Test-NetConnection|Test-Connection|Resolve-DnsName|Get-NetTCPConnection|Get-NetAdapter)\b",
    r"^(echo|printf|Write-(Output|Host|Information))\b",
    r"^find\b(?!.*\s-(?:exec|execdir|ok|okdir|delete|fprint0?|fprintf|fls)\b)",
    # Форматтеры только печатают уже полученные объекты.
    r"^(?:Format-(?:Table|List|Wide|Custom|Hex)|Out-Host|Out-Default)\b",
    r"^(?:grep|egrep|fgrep)\b",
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

    @lru_cache(maxsize=2048)
    def _classify_segment(self, segment: str) -> tuple[str, str]:
        """Tier ОДНОГО сегмента (уже без ; и | вне кавычек внутри него же)."""
        segment = segment.translate(_DASHES)
        if any(rx.search(segment) for rx in self.rx_destructive):
            return "destructive", "pattern:destructive"
        if any(rx.search(segment) for rx in self.rx_system):
            return "system", "pattern:system"
        # ForEach-Object/ForEach/% исполняет переданный член или scriptblock;
        # даже «безобидный» конвейер с ним не может быть auto.
        if _FOREACH_RE.match(segment):
            return "reversible", "guard:shell_syntax"
        if any(rx.search(segment) for rx in self.rx_read_only):
            # read-only-паттерны заякорены на начало сегмента и не видят
            # подвыражения/scriptblock/скобочные аргументы внутри. Такие
            # конструкции исполняют произвольный код — auto запрещён.
            if (has_command_substitution(segment)
                    or has_parenthesized_expression(segment)
                    or has_unquoted_brace(segment)):
                return "reversible", "guard:shell_syntax"
            return "read_only", "pattern:read_only"
        return "reversible", "fallback:default-deny"

    def _decide(self, target: Target, tier: str, rule: str) -> Decision:
        action = (self.target_over.get(target.name, {}).get(tier)
                  or self.matrix.get(target.scope, {}).get(tier)
                  or "confirm_id")
        for tag in target.tags:
            ov = self.overlays.get(tag, {}).get(tier)
            if ov and _RANK.get(ov, 0) > _RANK.get(action, 0):
                action = ov
                rule += f"+overlay:{tag}"
        return Decision(tier, action, rule)

    def classify(self, target: Target, command: str) -> Decision:
        # RouterOS REST: GET (без тела) — чтение, любой другой метод меняет
        # состояние роутера и требует PIN независимо от scope.
        if target.type == "routeros":
            from server.router.targets import _parse_routeros
            try:
                method, body, _path, _headers = _parse_routeros(command)
            except ValueError:
                pass
            else:
                if method in (None, "GET") and body is None:
                    # GET не меняет состояние, но остаётся default-deny:
                    # RouterOS-путь не проверяется read-only-паттернами.
                    return self._decide(target, "reversible", "routeros:read")
                return self._decide(target, "system", "routeros:mutating")

        segments = [s.strip() for s in _split_segments(command) if s.strip()]
        if not segments:
            tier, rule = "reversible", "fallback:empty"
        else:
            tier, rule = self._classify_segment(segments[0])
            for seg in segments[1:]:
                seg_tier, seg_rule = self._classify_segment(seg)
                if _TIER_RANK[seg_tier] > _TIER_RANK[tier]:
                    tier, rule = seg_tier, seg_rule
            if len(segments) > 1:
                rule += ":composite"

        if _PIPE_SHELL_RE.search(command) and _TIER_RANK[tier] < _TIER_RANK["system"]:
            tier, rule = "system", "guard:pipe_shell"

        dec = self._decide(target, tier, rule)
        pipe_read = bool(
            (_PIPE_READ_PS_RE if target.type in ("powershell", "winrm")
             else _PIPE_READ_RE).search(command)
        )
        reasons = []
        if any(_SENSITIVE_PATH_RE.search(s.translate(_DASHES))
               for s in segments):
            reasons.append("sensitive_path")
        if pipe_read:
            reasons.append("sensitive_pipe")
        if reasons:
            dec = Decision(
                "reversible" if dec.tier == "read_only" else dec.tier,
                "confirm_id",
                dec.rule + "+hardgate:" + "+".join(reasons),
            )
        return dec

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

    def record(self, raw: str, exit_code, state: str | None = None) -> None:
        self.total += 1
        if exit_code not in (0, None) or (state and state != "DONE"):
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