"""Реестр целей: hosts.yaml + встроенная local. Селекторы @alias/@all/@all:flt.

Rewrite ssh-целей: команда = ДАННЫЕ (аргумент ssh в одинарных кавычках pwsh,
внутренние одинарные удваиваются). Вырваться из контейнера нельзя по
построению. Heredoc-схема заменена на это: v3-обёртка требует одну строку.
"""
from __future__ import annotations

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
    type: str                    # powershell | ssh
    scope: str
    tags: tuple[str, ...] = ()
    host: str = ""
    user: str = ""
    port: int = 22
    tty: bool = False
    identity: str | None = None


def _make_target(name: str, spec: dict) -> Target:
    t = spec.get("type")
    if t not in ("ssh", "powershell"):
        raise ConfigError(f"{name}: type должен быть ssh|powershell")

    if t == "powershell":
        if spec.get("identity") is not None:
            raise ConfigError(f"{name}: identity не применима к powershell-цели")
        return Target(name=name, type=t, scope=spec.get("scope", "windows-local"),
                      tags=tuple(spec.get("tags") or []))

    host, user = str(spec.get("host", "")), str(spec.get("user", "root"))
    port = int(spec.get("port", 22))
    if not _HOST_RE.match(host):
        raise ConfigError(f"{name}: плохой host {host!r}")
    if not _USER_RE.match(user):
        raise ConfigError(f"{name}: плохой user {user!r}")
    if not 1 <= port <= 65535:
        raise ConfigError(f"{name}: плохой port {port}")

    identity = spec.get("identity")
    if identity is not None:
        identity = str(identity)
        if any(ch in identity for ch in "\r\n\x00"):
            raise ConfigError(f"{name}: identity содержит недопустимые символы")

    return Target(name=name, type=t, scope=spec.get("scope", "vps"),
                  tags=tuple(spec.get("tags") or []), host=host, user=user,
                  port=port, tty=bool(spec.get("tty", False)),
                  identity=identity)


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
        """'local' | 'vps1' | 'all' (все ssh) | 'all:nodes' (тег) | 'all:vps' (скоуп)."""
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
    """'@vps1 cmd' → ('vps1','cmd'); без @-префикса → ('local', raw)."""
    m = _RAW_RE.match(raw.strip())
    if not m:
        return "local", raw.strip()
    return m.group(1), m.group(2).strip()


def rewrite(target: Target, command: str) -> str:
    if target.type == "powershell":
        return command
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