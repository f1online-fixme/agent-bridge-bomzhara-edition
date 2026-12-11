"""Секреты: {{alias}} → значение. Подстановка только в момент исполнения,
маскирование — во всём, что уходит в журнал/через API.

Два режима маскирования:
  mask(text, aliases)    — команда/raw: только реально использованные алиасы,
                           значения ищутся по границам токена;
  mask_output(text)      — вывод/подсказки: все секреты, длинные значения
                           маскируются даже внутри слова, короткие/числовые —
                           только в контексте имени алиаса (`pin: 123`).

v0.5.12: маскирование не затрагивает цифры внутри IP-адресов и версий.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

_PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")
# fullmatch: '$' в конце принимал бы завершающий '\n' (Python-особенность)
_VALUE_RE = re.compile(r"[A-Za-z0-9._@:/\-+~=$]+")

# Значения короче/числовые слишком легко совпадают с обычным текстом:
# их маскируем только рядом с именем алиаса.
_CONTEXT_MAX_LEN = 2
_BOUNDARY_MAX_LEN = 4


class SecretError(ValueError):
    pass


def _is_context_only(value: str) -> bool:
    return value.isdigit() or len(value) <= _CONTEXT_MAX_LEN


def _needs_boundary(value: str) -> bool:
    return len(value) <= _BOUNDARY_MAX_LEN


def _boundary_re(value: str) -> re.Pattern:
    # v0.5.12: \. в lookbehind/lookahead, чтобы не маскировать цифры
    # внутри IP (192.168.88.1) или версий (3.8.1).
    return re.compile(
        r"(?<![a-zA-Z0-9_&<>\.])" + re.escape(value) + r"(?![a-zA-Z0-9_\.])"
    )


def _context_re(name: str, value: str) -> re.Pattern:
    """`alias: value`, `alias=value`, `"alias": "value"`."""
    return re.compile(
        r"(?i)(\b" + re.escape(name) + r"\b[\"']?\s*[:=]\s*[\"']?)"
        + re.escape(value)
        + r"(?![A-Za-z0-9_.])"
    )


def _sentinel(index: int) -> str:
    """Маркер, который не может встретиться в значении секрета.

    Значения состоят только из ASCII-символов _VALUE_RE, поэтому
    private-use символ + NUL гарантированно не совпадут с секретом.
    """
    return "\x00" + chr(0xE000 + index) + "\x00"


class SecretVault:
    def __init__(self, path=None):
        self._values: dict[str, str] = {}
        if path and Path(path).exists():
            data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
            for k, v in (data.get("secrets") or {}).items():
                v = str(v)
                if not _VALUE_RE.fullmatch(v):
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

    def _mask_items(self, text: str, items: list[tuple[str, str]],
                    output: bool) -> str:
        stashed: dict[str, str] = {}
        counter = 0

        def stash(name: str) -> str:
            nonlocal counter
            key = _sentinel(counter)
            counter += 1
            stashed[key] = "{{" + name + "}}"
            return key

        out = text
        for name, value in items:
            if not value:
                continue
            if output and _is_context_only(value):
                out = _context_re(name, value).sub(
                    lambda m, n=name: m.group(1) + stash(n), out)
            elif output and not _needs_boundary(value):
                # длинный секрет: маскируем и внутри соседнего текста
                if value in out:
                    out = out.replace(value, stash(name))
            else:
                out = _boundary_re(value).sub(lambda _m, n=name: stash(n), out)

        for key, placeholder in stashed.items():
            out = out.replace(key, placeholder)
        return out

    def _sorted_items(self, aliases: set[str] | None = None):
        items = sorted(self._values.items(), key=lambda kv: len(kv[1]),
                       reverse=True)
        if aliases is None:
            return items
        return [(name, value) for name, value in items if name in aliases]

    def mask(self, text: str, aliases: set[str] | None = None) -> str:
        """Маскировать команду/raw/rewritten.

        aliases=None — скрыть все значения (raw и карточки), иначе — только
        реально подставленные. Короткие значения ищем по границам токена:
        `@kvadra_1A` и `2>&1` не портятся, а `pin=1234` и `'1'` — маскируются.
        """
        if not text or not self._values:
            return text
        return self._mask_items(text, self._sorted_items(aliases), output=False)

    def mask_output(self, text: str, aliases: set[str] | None = None) -> str:
        """Маскировать вывод: все секреты, короткие — только в контексте."""
        if not text or not self._values:
            return text
        return self._mask_items(text, self._sorted_items(), output=True)
