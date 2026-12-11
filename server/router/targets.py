r"""Реестр целей: hosts.yaml + встроенная local. Селекторы @alias/@all/@all:flt.

v0.5.15: Исправлен SyntaxError в докстринге (добавлен raw-префикс r).
Разрешены обратные слэши в user (для MicrosoftAccount\user).
Добавлено экранирование одинарных кавычек для PSCredential.
"""
from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from urllib.parse import quote

import yaml

_HOST_RE = re.compile(r"^[A-Za-z0-9._-]+$")
# v0.5.15: добавлен \ для префиксов вида MicrosoftAccount\user или DOMAIN\user
_USER_RE = re.compile(r"^[a-z0-9_][a-z0-9._@\\-]*$", re.I)
# Имена целей и селекторы регистронезависимы: @VPS1 = @vps1, но при
# неоднозначности (foo/Foo) угадывать нельзя — UnknownSelector.
_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
# Берём весь токен селектора, чтобы неизвестное имя не обрезалось и
# попадало в сообщение unknown_target целиком.
_RAW_RE = re.compile(r"^@(\S+)\s*(.*)$", re.S)

# --- RouterOS: безопасная грамматика @mt_N ---------------------------------
# Разрешён только REST-путь + -X METHOD + -d/--data-raw '<json>' +
# -H 'Content-Type|Accept: application/json'. Всё остальное отклоняется,
# чтобы path/prefix не могли стать синтаксисом PowerShell.
_ROUTEROS_METHODS = ("GET", "POST", "PATCH", "PUT", "DELETE")
_ROUTEROS_JSON_HEADER = "Content-Type: application/json"
_ROUTEROS_HEADER_RE = re.compile(
    r"^(Content-Type|Accept):\s*application/json"
    r"(?:\s*;\s*charset=utf-8)?$", re.I)
# \w — буквы/цифры (в т.ч. Unicode), остальное — безопасные символы URL.
# Запрещены: ; $ ` кавычки, пробелы, | > < ( ) { } # \ и control-символы.
_ROUTEROS_PATH_RE = re.compile(r"^/[\w.~/*:@!%+,\-]*$", re.UNICODE)
_ROUTEROS_QUERY_RE = re.compile(r"^[\w.~/*:@!&=%?+,\-]*$", re.UNICODE)
_ROUTEROS_PATH_ERROR = (
    "routeros: недопустимые символы в REST-пути "
    "(запрещены ; $ ` кавычки, пробелы, | > < ( ) { } # \\ и т.п.)"
)


class ConfigError(ValueError):
    pass


class UnknownSelector(KeyError):
    pass


@dataclass(frozen=True)
class Target:
    name: str
    type: str                    # powershell | ssh | winrm | routeros
    scope: str
    tags: tuple[str, ...] = ()
    host: str = ""
    user: str = ""
    port: int = 22
    tty: bool = False
    identity: str | None = None
    password_alias: str | None = None
    protocol: str = "https"      # только для routeros


def _tags_tuple(value) -> tuple[str, ...]:
    """tags: [prod] → ('prod',), tags: prod → ('prod',), не строка-итератор."""
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(str(tag) for tag in value)


def _make_target(name: str, spec: dict) -> Target:
    if not isinstance(spec, dict):
        raise ConfigError(f"{name}: описание цели должно быть mapping")
    t = spec.get("type")
    if t not in ("ssh", "powershell", "winrm", "routeros"):
        raise ConfigError(f"{name}: type должен быть ssh|powershell|winrm|routeros")

    if t == "powershell":
        if spec.get("identity") is not None:
            raise ConfigError(f"{name}: identity не применима к powershell-цели")
        return Target(name=name, type=t, scope=spec.get("scope", "windows-local"),
                      tags=_tags_tuple(spec.get("tags")))

    host = str(spec.get("host", ""))
    if not _HOST_RE.fullmatch(host):
        raise ConfigError(f"{name}: плохой host {host!r}")
        
    default_user = "root" if t == "ssh" else "admin"
    user = str(spec.get("user", default_user))
    if not _USER_RE.match(user):
        raise ConfigError(f"{name}: плохой user {user!r}")

    try:
        default_port = 22 if t == "ssh" else (5985 if t == "winrm" else 443)
        raw_port = spec.get("port", default_port)
        if isinstance(raw_port, bool):
            raise ValueError("bool")
        port = int(raw_port)
    except (TypeError, ValueError):
        raise ConfigError(f"{name}: плохой port {spec.get('port')!r}")
        
    if not 1 <= port <= 65535:
        raise ConfigError(f"{name}: плохой port {port}")

    identity = spec.get("identity")
    if identity is not None:
        identity = str(identity)
        if any(ch in identity for ch in "\r\n\x00"):
            raise ConfigError(f"{name}: identity содержит недопустимые символы")

    password_alias = spec.get("password")
    if password_alias is not None:
        password_alias = str(password_alias)
        if not re.match(r"^[A-Za-z0-9_]+$", password_alias):
            raise ConfigError(f"{name}: password должен быть алиасом секрета (a-z0-9_)")

    protocol = spec.get("protocol", "https").lower()
    if t == "routeros" and protocol not in ("http", "https"):
        raise ConfigError(f"{name}: protocol для routeros должен быть http|https")
    if t != "routeros" and "protocol" in spec:
        raise ConfigError(f"{name}: protocol имеет смысл только для routeros")

    scope = spec.get("scope", "windows-local" if t == "winrm" else "vps")

    return Target(name=name, type=t, scope=scope,
                  tags=_tags_tuple(spec.get("tags")), host=host, user=user,
                  port=port, tty=bool(spec.get("tty", False)),
                  identity=identity, password_alias=password_alias,
                  protocol=protocol)


class TargetRegistry:
    def __init__(self, hosts_yaml_path=None):
        self._targets: dict[str, Target] = {
            "local": Target(name="local", type="powershell", scope="windows-local")
        }
        self._names_ci: dict[str, list[str]] = {"local": ["local"]}
        if hosts_yaml_path:
            from pathlib import Path
            p = Path(hosts_yaml_path)
            if p.exists():
                data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
                for name, spec in (data.get("targets") or {}).items():
                    if not _NAME_RE.match(name):
                        raise ConfigError(f"плохое имя цели {name!r}")
                    if name in self._targets:
                        raise ConfigError(f"дубль цели {name!r}")
                    self._targets[name] = _make_target(name, spec or {})
                    self._names_ci.setdefault(name.casefold(), []).append(name)

    def resolve(self, selector: str) -> list[Target]:
        if selector == "all" or selector.startswith("all:"):
            pool = [t for t in self._targets.values() if t.type == "ssh"]
            if ":" in selector:
                flt = selector.split(":", 1)[1]
                pool = [t for t in pool if flt == t.scope or flt in t.tags]
            if not pool:
                raise UnknownSelector(selector)
            return pool
        t = self._resolve_one(selector)
        if not t:
            raise UnknownSelector(selector)
        return [t]

    def _resolve_one(self, selector: str) -> Target | None:
        t = self._targets.get(selector)
        if t is not None:
            return t
        matches = self._names_ci.get(selector.casefold(), [])
        # Неоднозначный регистр (foo/Foo) не угадываем.
        if len(matches) == 1:
            return self._targets[matches[0]]
        return None

    def lookup(self, name: str) -> Target | None:
        return self._resolve_one(name)


def parse_raw(raw: str) -> tuple[str, str]:
    m = _RAW_RE.match(raw.strip())
    if not m:
        return "local", raw.strip()
    return m.group(1), m.group(2).strip()


def _ps_quote(value: str) -> str:
    """Строковый литерал PowerShell в одинарных кавычках.

    build_wrapped() затем удваивает кавычки ещё раз для внешней обёртки
    Invoke-Expression — это ожидаемо и сохраняет исходное значение.
    """
    return "'" + value.replace("'", "''") + "'"


def _routeros_tokens(command: str) -> list[tuple[str, str | None]]:
    """Токенизатор простой грамматики @mt_N.

    Возвращает (значение, кавычка), где кавычка — None, "'" или '"'.
    Одинарные кавычки — данные, двойные допускаются только для -H
    (значение проверяется отдельно). Внутри двойных кавычек запрещены
    $ и backtick: иначе PowerShell раскроет их до проверки.
    """
    tokens: list[tuple[str, str | None]] = []
    i, n = 0, len(command)
    while i < n:
        while i < n and command[i].isspace():
            i += 1
        if i >= n:
            break
        ch = command[i]
        if ch in ("'", '"'):
            quote_ch = ch
            i += 1
            buf: list[str] = []
            closed = False
            while i < n:
                ch = command[i]
                if ch == quote_ch:
                    if quote_ch == "'" and i + 1 < n and command[i + 1] == "'":
                        buf.append("'")
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                if quote_ch == '"' and ch in "$`":
                    raise ConfigError(
                        "routeros: $ и backtick в двойных кавычках запрещены")
                buf.append(ch)
                i += 1
            if not closed:
                raise ConfigError("routeros: незакрытая кавычка")
            tokens.append(("".join(buf), quote_ch))
        else:
            start = i
            while i < n and not command[i].isspace() and command[i] not in "'\"":
                i += 1
            tokens.append((command[start:i], None))
    return tokens


def _validate_routeros_path(path: str) -> None:
    path_part, sep, query = path.partition("?")
    if not _ROUTEROS_PATH_RE.match(path_part):
        raise ConfigError(_ROUTEROS_PATH_ERROR)
    if sep and not _ROUTEROS_QUERY_RE.match(query):
        raise ConfigError(_ROUTEROS_PATH_ERROR)


def _encode_routeros_path(path: str) -> str:
    """Percent-encoding пути и query. '/' и '*' сохраняем (RouterOS ID)."""
    path_part, sep, query = path.partition("?")
    encoded = quote(path_part, safe="/*:@!")
    if sep:
        encoded += "?" + quote(query, safe="=&+*,:@!?")
    return encoded


def _parse_routeros(command: str) -> tuple[str | None, str | None, str, list[str]]:
    """Разбор @mt_N: (method, json_body, path, headers).

    Грамматика намеренно узкая: любые флаги/токены вне неё — ConfigError,
    а не «сырой prefix» в PowerShell.
    """
    if "\n" in command or "\r" in command:
        raise ConfigError("routeros: команда должна быть одной строкой")
    tokens = _routeros_tokens(command.strip())
    if not tokens:
        raise ConfigError("routeros: пустая команда")

    method: str | None = None
    body: str | None = None
    path: str | None = None
    headers: list[str] = []

    i = 0
    while i < len(tokens):
        value, quoted = tokens[i]
        if quoted is not None:
            raise ConfigError(f"routeros: неожиданная строка {value!r}")
        if value == "-X":
            if method is not None:
                raise ConfigError("routeros: -X указан дважды")
            if i + 1 >= len(tokens) or tokens[i + 1][1] is not None:
                raise ConfigError("routeros: после -X нужен метод без кавычек")
            method = tokens[i + 1][0].upper()
            if method not in _ROUTEROS_METHODS:
                raise ConfigError(f"routeros: метод {method} не поддерживается")
            i += 2
            continue
        if value in ("-d", "--data-raw"):
            if body is not None:
                raise ConfigError(f"routeros: {value} указан дважды")
            if i + 1 >= len(tokens) or tokens[i + 1][1] != "'":
                raise ConfigError(
                    f"routeros: тело {value} должно быть в одинарных кавычках")
            body = tokens[i + 1][0]
            i += 2
            continue
        if value == "-H":
            if i + 1 >= len(tokens) or tokens[i + 1][1] not in ("'", '"'):
                raise ConfigError("routeros: -H требует значение в кавычках")
            header = tokens[i + 1][0]
            if not _ROUTEROS_HEADER_RE.match(header):
                raise ConfigError(
                    "routeros: -H поддерживает только "
                    "Content-Type/Accept: application/json")
            headers.append(header)
            i += 2
            continue
        if value.startswith("-"):
            raise ConfigError(f"routeros: неподдерживаемый флаг {value!r}")
        if path is not None:
            raise ConfigError(f"routeros: лишний токен {value!r}")
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", value, re.I):
            raise ConfigError(
                "routeros: полный URL не поддерживается — укажите REST-путь")
        if not value.startswith("/"):
            value = "/" + value
        _validate_routeros_path(value)
        path = value
        i += 1

    if path is None:
        raise ConfigError("routeros: не указан REST-путь")

    if body is not None:
        try:
            parsed = json.loads(body)
        except RecursionError:
            # Очень глубокая вложенность: json.loads упирается в лимит
            # рекурсии. Тело уже находится в одинарных кавычках и будет
            # экранировано rewrite(), поэтому не роняем запрос и не
            # нормализуем JSON — RouterOS сам ответит на такое тело.
            parsed = None
        except ValueError as e:
            raise ConfigError(
                f"routeros: тело -d/--data-raw должно быть валидным JSON: {e}"
            ) from e
        if parsed is not None:
            body = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
        if method is None:
            method = "POST"
    return method, body, path, headers


def rewrite(target: Target, command: str) -> str:
    if target.type == "powershell":
        return command

    if target.type == "ssh":
        q = command.replace("'", "''")
        parts = ["ssh"]
        if target.identity:
            ident = target.identity.replace("'", "''")
            parts += ["-i", f"'{ident}'"]
        parts += ["-p", str(target.port)]
        parts += ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                  "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=2", "-T"]
        if target.tty:
            parts.append("-t")
        
        parts += [f"'{target.user}@{target.host}'", f"'{q}'"]
        return " ".join(parts)

    if target.type == "winrm":
        b64_cmd = base64.b64encode(command.encode("utf-16le")).decode("ascii")
        
        remote_sb = (
            f"$ErrorActionPreference='Stop'; "
            f"try {{ "
            f"  $cmd = [Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('{b64_cmd}')); "
            f"  $o = Invoke-Expression -Command $cmd 2>&1 | Out-String; "
            f"  if ($o) {{ Write-Output $o }}; "
            f"  if ($LASTEXITCODE -is [int]) {{ Write-Output $LASTEXITCODE }} "
            f"  else {{ if ($?) {{ Write-Output 0 }} else {{ Write-Output 1 }} }} "
            f"}} catch {{ "
            f"  Write-Output \"ERR: $($_.Exception.Message)\"; Write-Output 1 "
            f"}}"
        )

        cred_part = ""
        cred_arg = ""
        if target.password_alias:
            # v0.5.15: экранируем одинарные кавычки в логине для PS
            safe_user = target.user.replace("'", "''")
            cred_part = f"$p = New-Object System.Management.Automation.PSCredential('{safe_user}', (ConvertTo-SecureString '{{{{{target.password_alias}}}}}' -AsPlainText -Force)); "
            cred_arg = "-Credential $p"

        return (
            f"{cred_part}"
            f"$s = New-PSSession -ComputerName '{target.host}' -Port {target.port} {cred_arg} -ErrorAction Stop; "
            f"try {{ "
            f"  $r = @(Invoke-Command -Session $s -ScriptBlock {{ {remote_sb} }}); "
            f"  $rc = 0; "
            f"  if ($r.Count -gt 0) {{ "
            f"    $last = $r[-1]; "
            f"    if ($last -is [int] -or \"$last\" -match '^-?\\d+$') {{ "
            f"      $rc = [int]$last; "
            f"      if ($r.Count -gt 1) {{ $r = $r[0..($r.Count-2)] }} else {{ $r = @() }} "
            f"    }} "
            f"  }}; "
            f"  $r | ForEach-Object {{ $_ }}; "
            f"  $global:LASTEXITCODE = $rc "
            f"}} catch {{ "
            f"  \"ERR: $($_.Exception.Message)\"; $global:LASTEXITCODE = 1 "
            f"}} finally {{ "
            f"  Remove-PSSession $s -ErrorAction SilentlyContinue "
            f"}}"
        )

    if target.type == "routeros":
        method, body, path, headers = _parse_routeros(command)
        url = (f"{target.protocol}://{target.host}/rest"
               f"{_encode_routeros_path(path)}")

        parts = ["curl", "-sk"]
        if target.password_alias:
            auth = target.user + ":{{" + target.password_alias + "}}"
            parts += ["-u", _ps_quote(auth)]
        if method is not None:
            parts += ["-X", method]
        for header in headers:
            parts += ["-H", _ps_quote(header)]
        if body is not None:
            parts += ["-d", _ps_quote(body)]
        if (method in ("POST", "PATCH", "PUT") or body is not None) \
                and not any(h.lower().startswith("content-type:") for h in headers):
            parts += ["-H", _ps_quote(_ROUTEROS_JSON_HEADER)]
        parts.append(_ps_quote(url))
        return " ".join(parts)

    raise ConfigError(f"неизвестный тип цели: {target.type}")