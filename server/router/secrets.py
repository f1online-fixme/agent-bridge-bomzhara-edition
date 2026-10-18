"""Секреты: {{alias}} → значение. Подстановка только в момент исполнения,
маскирование — во всём, что уходит в журнал/через API.

v0.5.8: resolve() теперь возвращает (текст, set[aliases]). mask() принимает
необязательный aliases: маскирует только указанные секреты (контекстное
маскирование). Это фиксит баг, когда пароль от одной цели маскировал
цифры/слова в выводе команды для другой цели.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

_PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-z0-9_]+)\s*\}\}")
_VALUE_RE = re.compile(r"^[A-Za-z0-9._@:/\-+~=$]+$")


class SecretError(ValueError):
    pass


class SecretVault:
    def __init__(self, path=None):
        self._values: dict[str, str] = {}
        if path and Path(path).exists():
            data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
            for k, v in (data.get("secrets") or {}).items():
                v = str(v)
                if not _VALUE_RE.match(v):
                    raise SecretError(f"секрет {k}: недопустимые символы значения")
                self._values[k] = v

    def check(self, text: str) -> None:
        for name in _PLACEHOLDER_RE.findall(text):
            if name not in self._values:
                raise SecretError(f"неизвестный алиас секрета: {{{{{name}}}}}")

    def resolve(self, text: str) -> tuple[str, set[str]]:
        self.check(text)
        used = set(_PLACEHOLDER_RE.findall(text))
        resolved = _PLACEHOLDER_RE.sub(lambda m: self._values[m.group(1)], text)
        return resolved, used

    def mask(self, text: str, aliases: set[str] | None = None) -> str:
        """Если aliases передан — маскирует только их.
        Если aliases is None — маскирует все (обратная совместимость)."""
        for name, v in self._values.items():
            if not v:
                continue
            if aliases is not None and name not in aliases:
                continue
            # lookarounds не дают зацепить подстроку внутри слова/числа
            pattern = r"(?<![a-zA-Z0-9_&<>])" + re.escape(v) + r"(?![a-zA-Z0-9_])"
            text = re.sub(pattern, "{{" + name + "}}", text)
        return text