"""Секреты: {{alias}} → значение. Подстановка только в момент исполнения,
маскирование — во всём, что уходит в журнал/через API.

Allowlist символов значения: токены, пароли, IP, URL — да; backslash и
кавычки — НЕТ (ошибка при загрузке конфига, не в рантайме).
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

_PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-z0-9_]+)\s*\}\}")
_VALUE_RE = re.compile(r"^[A-Za-z0-9._@:/\-+~=]+$")
# Намеренно не допускаем \ " ' ` $ ( ) { } [ ] < > | & ; пробелы и переводы строк:
# значение секрета попадает в rewritten-команду как данные, и любой из этих
# символов может вырваться из обёртки. Пути к ssh-ключам задавай в hosts.yaml
# через identity, а не через {{alias}}.
_MASK_MIN_LEN = 8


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

    def resolve(self, text: str) -> str:
        self.check(text)
        return _PLACEHOLDER_RE.sub(lambda m: self._values[m.group(1)], text)

    def mask(self, text: str) -> str:
        for name, v in self._values.items():
            if v and v in text:
                text = text.replace(v, "{{" + name + "}}")
        return text