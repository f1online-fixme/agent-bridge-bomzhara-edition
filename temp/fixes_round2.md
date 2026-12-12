# agent-bridge — исправления раунда 2

Проверено на копии вашего проекта: ваши тесты — те же 276 passed (8 failed и ошибка сбора существовали до моих правок, см. ответ), раунд 1 — 232/232, раунд 2 — см. протокол.

Формат: `папка\файл - цель - заменить на`. Файлы у вас с CRLF — сохраняйте.

## 1. `server\router\policy.py` - DEFAULT_READ_ONLY (список целиком) - заменить на
```python
DEFAULT_READ_ONLY = [
    r"^(Get-|Test-|Measure-|Select-|Sort-|Where-|ForEach-|ConvertTo-|ConvertFrom-|Out-String|Compare-Object)\b",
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
```

## 2. `server\router\policy.py` - DEFAULT_SYSTEM (список целиком) - заменить на
```python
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
    r"\bjournalctl\b[^|;&]*\s--(?:rotate|vacuum-\w+|flush|sync|relinquish-var|smart-relinquish-var)\b",
    r"^\s*ss\b[^|;&]*\s(?:-[a-zA-Z]*K\b|--kill\b)",
    r"^\s*hostname\s+(?:-F|--file|-b|--boot)\b",
    r"\b(?:Restart|Stop)-Computer\b",
]
```

## 3. `server\router\policy.py` - _SENSITIVE_PATH_RE (целиком) - заменить на
```python
_SENSITIVE_PATH_RE = re.compile(
    r"(?:^|[\s'\"\\/=])(?:secrets?\.ya?ml|token\.secret|\.env(?:\.[\w-]+)?|\.netrc|\.git-credentials|\.pgpass"
    r"|x-ui\.db|wg\d*\.conf|shadow|gshadow|master\.passwd|\.bash_history)(?![\w.-])"
    r"|\bid_(?:rsa|dsa|ecdsa|ed25519)\b(?!\.pub)"
    r"|\.(?:pem|pfx|p12|kdbx|ppk|key)\b"
    r"|[\\/]\.(?:ssh|aws|kube|gnupg|docker)[\\/]"
    r"|[\\/]etc[\\/](?:ssh[\\/]ssh_host_|wireguard[\\/]|x-ui[\\/])"
    r"|/proc/[^\s/]+/environ"
    r"|(?:^|[\s'\"\\/])(?:config|secrets?|\.ssh|\.aws)[\\/]\*"
    r"|(?:^|[\s'\"\\/])config[\\/][^\s|;&]*[*?]"
    r"|(?:^|[\s'\"\\/])(?:token|secret|\.env|id_)[\w.-]*\*",
    re.I,
)
```

## 4. `server\router\secrets.py` - SecretVault.__init__ (метод целиком) - заменить на
```python
    def __init__(self, path=None):
        self._values: dict[str, str] = {}
        if path and Path(path).exists():
            data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
            for k, v in (data.get("secrets") or {}).items():
                v = str(v)
                if not _VALUE_RE.fullmatch(v):
                    raise SecretError(f"секрет {k}: недопустимые символы значения")
                self._values[k] = v
            # токен моста лежит рядом (config/token.secret): его тоже нельзя отдавать в вывод
            tok_file = Path(path).with_name("token.secret")
            if tok_file.exists():
                tok = tok_file.read_text(encoding="utf-8").strip()
                if tok and "bridge_token" not in self._values:
                    self._values["bridge_token"] = tok

    def check
```

## 5. `server\router\policy.py` - PolicyEngine._classify_segment (метод целиком) - заменить на
```python
    @lru_cache(maxsize=2048)
    def _classify_segment(self, segment: str) -> tuple[str, str]:
        """Tier ОДНОГО сегмента (уже без ; и | вне кавычек внутри него же)."""
        segment = segment.translate(_DASHES)
        if any(rx.search(segment) for rx in self.rx_destructive):
            return "destructive", "pattern:destructive"
        if any(rx.search(segment) for rx in self.rx_system):
            return "system", "pattern:system"
        if any(rx.search(segment) for rx in self.rx_read_only):
            # read-only-паттерны заякорены на начало сегмента и не видят
            # подвыражения/scriptblock/скобочные аргументы внутри. Такие
            # конструкции исполняют произвольный код — auto запрещён.
            # ForEach-Object вызывает метод/свойство по имени без скобок
            # (`| ForEach-Object Delete`), поэтому он никогда не read-only.
            if (has_command_substitution(segment)
                    or has_parenthesized_expression(segment)
                    or has_unquoted_brace(segment)
                    or _FOREACH_RE.match(segment)):
                return "reversible", "guard:shell_syntax"
            return "read_only", "pattern:read_only"
        return "reversible", "fallback:default-deny"
```

## 6. `server\router\policy.py` - новая константа _FOREACH_RE (после _PIPE_SHELL_RE) - заменить на
```python
_PIPE_SHELL_RE = re.compile(
    r"\b(?:curl|wget)\b[^|;&]*\|\s*(?:sudo\s+)?(?:ba|z|k|da)?sh\b",
    re.I,
)

# ForEach-Object/foreach/% с «голым» именем члена (Delete, Kill) исполняют метод без скобок
_FOREACH_RE = re.compile(r"^(?:ForEach-Object|ForEach|%)\b", re.I)
```
