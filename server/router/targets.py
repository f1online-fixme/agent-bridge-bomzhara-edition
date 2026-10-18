"""Реестр целей: hosts.yaml + встроенная local. Селекторы @alias/@all/@all:flt.

v0.5.9: Обертка routeros теперь умно парсит аргументы curl (флаги -X, -d) и 
корректно формирует URL (путь всегда уходит в конец). Добавлен авто-заголовок 
Content-Type: application/json для PATCH/PUT/POST.
"""
from __future__ import annotations

import base64
import re
from dataclasses import dataclass

import yaml

_HOST_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_USER_RE = re.compile(r"^[a-z_][a-z0-9._-]*$", re.I)
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_RAW_RE = re.compile(r"^@([a-z0-9_:]+)\s*(.*)$", re.S)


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


def _make_target(name: str, spec: dict) -> Target:
    t = spec.get("type")
    if t not in ("ssh", "powershell", "winrm", "routeros"):
        raise ConfigError(f"{name}: type должен быть ssh|powershell|winrm|routeros")

    if t == "powershell":
        if spec.get("identity") is not None:
            raise ConfigError(f"{name}: identity не применима к powershell-цели")
        return Target(name=name, type=t, scope=spec.get("scope", "windows-local"),
                      tags=tuple(spec.get("tags") or []))

    host = str(spec.get("host", ""))
    if not _HOST_RE.match(host):
        raise ConfigError(f"{name}: плохой host {host!r}")
        
    default_user = "root" if t == "ssh" else "admin"
    user = str(spec.get("user", default_user))
    if not _USER_RE.match(user):
        raise ConfigError(f"{name}: плохой user {user!r}")

    try:
        default_port = 22 if t == "ssh" else (5985 if t == "winrm" else 443)
        port = int(spec.get("port", default_port))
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
        if not re.match(r"^[a-z0-9_]+$", password_alias):
            raise ConfigError(f"{name}: password должен быть алиасом секрета (a-z0-9_)")

    protocol = spec.get("protocol", "https").lower()
    if t == "routeros" and protocol not in ("http", "https"):
        raise ConfigError(f"{name}: protocol для routeros должен быть http|https")
    if t != "routeros" and "protocol" in spec:
        raise ConfigError(f"{name}: protocol имеет смысл только для routeros")

    scope = spec.get("scope", "windows-local" if t == "winrm" else "vps")

    return Target(name=name, type=t, scope=scope,
                  tags=tuple(spec.get("tags") or []), host=host, user=user,
                  port=port, tty=bool(spec.get("tty", False)),
                  identity=identity, password_alias=password_alias,
                  protocol=protocol)


class TargetRegistry:
    def __init__(self, hosts_yaml_path=None):
        self._targets: dict[str, Target] = {
            "local": Target(name="local", type="powershell", scope="windows-local")
        }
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

    def resolve(self, selector: str) -> list[Target]:
        if selector == "all" or selector.startswith("all:"):
            pool = [t for t in self._targets.values() if t.type == "ssh"]
            if ":" in selector:
                flt = selector.split(":", 1)[1]
                pool = [t for t in pool if flt == t.scope or flt in t.tags]
            if not pool:
                raise UnknownSelector(selector)
            return pool
        t = self._targets.get(selector)
        if not t:
            raise UnknownSelector(selector)
        return [t]
    
    def lookup(self, name: str) -> Target | None:
        return self._targets.get(name)    


def parse_raw(raw: str) -> tuple[str, str]:
    m = _RAW_RE.match(raw.strip())
    if not m:
        return "local", raw.strip()
    return m.group(1), m.group(2).strip()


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
        parts += [f"{target.user}@{target.host}", f"'{q}'"]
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
            cred_part = f"$p = New-Object System.Management.Automation.PSCredential('{target.user}', (ConvertTo-SecureString '{{{{{target.password_alias}}}}}' -AsPlainText -Force)); "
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
        auth = f"-u '{target.user}:{{{{{target.password_alias}}}}}'" if target.password_alias else ""
        path = command.strip()
        
        # Если это чистый GET-запрос (начинается с /)
        if path.startswith("/"):
            return f"curl -sk {auth} {target.protocol}://{target.host}/rest{path}"
            
        # Если передан полный URL
        if "http://" in path or "https://" in path:
             return f"curl -sk {auth} {path}"
             
        # Если передана команда с флагами curl, ищем путь в конце
        m = re.search(r'(?:^|\s)(/[^\s]+)\s*$', path)
        if m:
            rest_path = m.group(1)
            prefix = path[:m.start()].strip()
            
            # Добавляем Content-Type для мутаций, если его нет
            if re.search(r'-X\s+(PATCH|PUT|POST)', prefix, re.I) and '-H' not in prefix:
                prefix += ' -H "Content-Type: application/json"'
                
            return f"curl -sk {auth} {prefix} {target.protocol}://{target.host}/rest{rest_path}"
            
        # Fallback
        return f"curl -sk {auth} {target.protocol}://{target.host}/rest/{path}"

    raise ConfigError(f"неизвестный тип цели: {target.type}")