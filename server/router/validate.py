"""Структурная валидация: ФОРМА команды, не семантика."""
from __future__ import annotations

import re
from dataclasses import dataclass

from server.router.syntax import (has_unquoted_redirect as _has_unquoted_redirect,
                                  split_segments)

MAX_LEN = 4000

_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_DECORATIVE_RE = re.compile(r"[→←✓✔✗✘⚠✅❌]")
# Trojan Source: bidi-override/isolate и zero-width/BOM невидимы в карточке
# подтверждения, поэтому команду с ними нельзя показывать как безопасную.
_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")

def _has_decorative_tail(command: str) -> bool:
    """Стрелки/эмодзи = пояснение ТОЛЬКО если они вне кавычек И вне позиции
    'паттерна поиска' (стрелка внутри кавычек Select-String/grep — легитимные
    данные). Раньше кавычки не отслеживались вовсе — echo "→" отклонялся
    как декор, хотя символ там — обычные данные внутри строкового литерала."""
    q = None
    found_unquoted = False
    for ch in command:
        if q:
            if ch == q:
                q = None
            continue
        if ch in "'\"":
            q = ch
        elif _DECORATIVE_RE.match(ch):
            found_unquoted = True
    if not found_unquoted:
        return False
    # если команда — поиск/фильтр (Select-String, grep, Where-Object) —
    # стрелки в паттерне = данные, не декор
    if re.search(r"\b(Select-String|grep|Where-Object|findstr|sls)\b", command, re.I):
        return False
    return True

_FOREVER: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\b(tail|journalctl|docker\s+logs|kubectl\s+logs)\b"
                r"[^|;&]*\s(?:-f|--follow|-F|-[A-Za-z]*[fF][A-Za-z0-9]*)\b",
                re.I), "infinite -f"),
    (re.compile(r"^\s*(?:sudo\s+)?watch\s"), "watch"),
    (re.compile(r"^\s*(htop|less|more)\b"), "interactive TUI"),
    (re.compile(r"^\s*top\b(?!.*\s-b\b)"), "interactive TUI"),
    (re.compile(r"\bping\b[^|;&]*\s-t\b", re.I), "ping -t (Windows)"),
    (re.compile(r"\bGet-Content\b[^|;&]*\s-Wait\b", re.I), "Get-Content -Wait"),
]

@dataclass
class Issue:
    code: str
    message: str

def _segments(cmd: str) -> list[str]:
    """Разбиение по ; , | и & вне кавычек (для поиска bare exit).

    Экранирование кавычек учитывается общим сканером server.router.syntax.
    """
    return split_segments(cmd)

def has_unquoted_redirect(cmd: str) -> bool:
    """'>' вне кавычек = запись.

    Возвращает True, если команда перенаправляет поток В ФАЙЛ или на другой
    дескриптор, кроме чистого fd-дублирования.

    Не считаются записью:
      - 2>&1, >&2 (fd-дублирование — stderr в stdout и наоборот)
    Считаются записью:
      - > file, >> file (stdout в файл)
      - 2> file (stderr в файл)
      - &> file, >& file (stdout+stderr в файл)
      - *> file (PowerShell: все потоки в файл)
    """
    return _has_unquoted_redirect(cmd)

_EXIT_RE = re.compile(r"^(?:exit|logout)(?:\b|\()", re.I)
_ENV_EXIT_RE = re.compile(
    r"^\s*\[(?:System\.)?Environment\]::Exit\s*\(", re.I)

def validate(command: str) -> list[Issue]:
    issues: list[Issue] = []
    if not command.strip():
        issues.append(Issue("empty", "пустая команда"))
    if "\n" in command or "\r" in command or "\u2028" in command or "\u2029" in command:
        issues.append(Issue("multiline", "команда должна быть одной строкой (контракт)"))
    if _SURROGATE_RE.search(command):
        issues.append(Issue("invalid_unicode", "lone surrogate в команде"))
    if len(command) > MAX_LEN:
        issues.append(Issue("too_long", f"> {MAX_LEN} символов"))
    if _CTRL_RE.search(command):
        issues.append(Issue("control_chars", "control-символы запрещены"))
    if _INVISIBLE_RE.search(command):
        issues.append(Issue("invisible_chars",
                            "невидимые/bidi-символы запрещены (Trojan Source)"))
    if _has_decorative_tail(command):
        issues.append(Issue("decorative",
                            "команда содержит пояснительные символы (стрелки/эмодзи) — "
                            "вероятно, это текст из чата, а не команда"))
    seen: set[tuple[str, str]] = set()

    def add(code: str, message: str) -> None:
        key = (code, message)
        if key not in seen:
            seen.add(key)
            issues.append(Issue(code, message))

    for seg in _segments(command):
        s = seg.strip()
        if _EXIT_RE.match(s) or _ENV_EXIT_RE.match(s):
            add("exit_forbidden", "bare exit убивает сессию")
        for rx, name in _FOREVER:
            if rx.search(s):
                add("infinite", f"вечная команда: {name}")
    return issues