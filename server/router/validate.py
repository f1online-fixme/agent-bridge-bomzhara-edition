"""Структурная валидация: ФОРМА команды, не семантика."""
from __future__ import annotations

import re
from dataclasses import dataclass

MAX_LEN = 4000

_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_DECORATIVE_RE = re.compile(r"[→←✓✗⚠]")

def _has_decorative_tail(command: str) -> bool:
    """Стрелки/эмодзи = пояснение ТОЛЬКО если они вне кавычек И
    вне позиции 'паттерна поиска' (стрелка внутри кавычек Select-String/grep
    — легитимные данные). Практичный критерий: если команда содержит
    Select-String/grep/findstr с паттерном — стрелки в паттерне = данные."""
    if not _DECORATIVE_RE.search(command):
        return False
    # если команда — поиск/фильтр (Select-String, grep, Where-Object) —
    # стрелки в паттерне = данные, не декор
    if re.search(r"\b(Select-String|grep|Where-Object|findstr|sls)\b", command, re.I):
        return False
    # стрелки после @цели без кавычек-контекста = декор
    return True

_FOREVER: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\b(tail|journalctl|docker\s+logs|kubectl\s+logs)\b[^|;&]*\s(?:-f|--follow)\b"), "infinite -f"),
    (re.compile(r"^\s*watch\s"), "watch"),
    (re.compile(r"^\s*(top|htop|less|more)\b"), "interactive TUI"),
]

@dataclass
class Issue:
    code: str
    message: str

def _segments(cmd: str) -> list[str]:
    """Грубое разбиение по ; , | и && вне кавычек (для поиска bare exit)."""
    parts, buf, q = [], [], None
    i, n = 0, len(cmd)
    while i < n:
        ch = cmd[i]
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
        if ch == "&" and i + 1 < n and cmd[i + 1] == "&":
            parts.append("".join(buf))
            buf = []
            i += 2
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts

def has_unquoted_redirect(cmd: str) -> bool:
    """'>' вне кавычек = запись. 2>/&> (stderr) не считаем."""
    q = None
    for i, ch in enumerate(cmd):
        if q:
            if ch == q:
                q = None
            continue
        if ch in "'\"":
            q = ch
        elif ch == ">" and (i == 0 or cmd[i - 1] not in "123&"):
            return True
    return False

def validate(command: str) -> list[Issue]:
    issues: list[Issue] = []
    if "\n" in command.strip():
        issues.append(Issue("multiline", "команда должна быть одной строкой (контракт)"))
    if len(command) > MAX_LEN:
        issues.append(Issue("too_long", f"> {MAX_LEN} символов"))
    if _CTRL_RE.search(command):
        issues.append(Issue("control_chars", "control-символы запрещены"))
    if _has_decorative_tail(command):
        issues.append(Issue("decorative",
                            "команда содержит пояснительные символы (стрелки/эмодзи) — "
                            "вероятно, это текст из чата, а не команда"))
    for seg in _segments(command):
        s = seg.strip()
        first = s.split(" ", 1)[0] if s else ""
        if first == "exit" or first.startswith("exit "):
            issues.append(Issue("exit_forbidden", "bare exit убивает сессию"))
    for rx, name in _FOREVER:
        if rx.search(command):
            issues.append(Issue("infinite", f"вечная команда: {name}"))
    return issues