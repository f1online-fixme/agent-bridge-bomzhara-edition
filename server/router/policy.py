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

# ранжирование tier'ов ДЛЯ составной команды: при разбиении по сегментам
# берём самый строгий tier среди всех сегментов. read_only — единственный
# tier, допускающий action=auto, поэтому он должен быть самым слабым.
_TIER_RANK = {"read_only": 0, "reversible": 1, "system": 2, "destructive": 3}

def _split_segments(command: str) -> list[str]:
  """Грубое разбиение по ; , | (и ||) и & (и &&) вне кавычек. Одиночный &
  в POSIX-шеллах (bash/ash — в т.ч. ssh/OpenWRT-цели) — оператор фона,
  такой же реальный разделитель команд, как ; — без него 'ls & touch x'
  классифицировался бы одним сегментом по первому слову. Разбиение может
  только ужесточить итоговый tier, никогда не ослабить — лишний сплит не
  теряет уже найденную опасность ни в одном сегменте.

  Исключение: &1, &2, &> — часть синтаксиса redirect (stderr → stdout
  или в файл), а не разделитель команд. Без этого 'echo hi 2>&1'
  разрезалось бы на 'echo hi 2' и '1', а '1' — неопознанная команда
  → fallback reversible, что ложно поднимало tier read_only-команды."""
  parts, buf, q = [], [], None
  i, n = 0, len(command)
  while i < n:
      ch = command[i]
      if q:
          if ch == q:
              q = None
          buf.append(ch)
          i += 1
          continue
      if ch in "'\"":
          q = ch
          buf.append(ch)
          i += 1
          continue
      if ch in ";|":
          parts.append("".join(buf))
          buf = []
          i += 1
          continue
      if ch == "&":
          # && — разделитель команд
          if i + 1 < n and command[i + 1] == "&":
              parts.append("".join(buf))
              buf = []
              i += 2
              continue
          # &1, &2, &> — часть redirect, НЕ разделитель
          if i + 1 < n and (command[i + 1].isdigit() or command[i + 1] == ">"):
              buf.append(ch)
              i += 1
              continue
          # одиночный & — разделитель (фоновое исполнение)
          parts.append("".join(buf))
          buf = []
          i += 1
          continue
      buf.append(ch)
      i += 1
  parts.append("".join(buf))
  return parts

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
    # RouterOS: сброс конфигурации и восстановление backup необратимы.
    r"/system/reset-configuration\b",
    r"/system/backup/load\b",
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

    def _classify_segment(self, segment: str) -> tuple[str, str]:
        """Tier ОДНОГО сегмента (уже без ; и | вне кавычек внутри него же)."""
        if any(rx.search(segment) for rx in self.rx_destructive):
            return "destructive", "pattern:destructive"
        if any(rx.search(segment) for rx in self.rx_system):
            return "system", "pattern:system"
        if any(rx.search(segment) for rx in self.rx_read_only):
            return "read_only", "pattern:read_only"
        return "reversible", "fallback:default-deny"

    def classify(self, target: Target, command: str) -> Decision:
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