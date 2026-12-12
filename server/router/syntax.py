"""Скан кавычек и активного синтаксиса для команд неизвестного диалекта.

Команда может быть bash (ssh-цели) или PowerShell (local/winrm). На этапе
классификации диалект достоверно неизвестен, поэтому берём ОБЪЕДИНЕНИЕ
разметки «вне кавычек» для POSIX-шелла и PowerShell: если символ активен
хотя бы в одном диалекте, считаем его активным. Это может только разбить
команду на большее число сегментов / найти больше опасного синтаксиса,
то есть ужесточить проверку, но не ослабить её.
"""
from __future__ import annotations

_POSIX = "posix"
_POWERSHELL = "powershell"


def _mask(command: str, dialect: str) -> list[bool]:
    """True для индексов, находящихся вне кавычек в указанном диалекте."""
    n = len(command)
    active = [True] * n
    quote: str | None = None
    i = 0
    while i < n:
        ch = command[i]
        if quote is None:
            if ch in "'\"":
                quote = ch
                active[i] = False
                i += 1
                continue
            if dialect == _POSIX and ch == "\\":
                active[i] = False
                if i + 1 < n:
                    active[i + 1] = False
                i += 2
                continue
            if dialect == _POWERSHELL and ch == "`":
                active[i] = False
                if i + 1 < n:
                    active[i + 1] = False
                i += 2
                continue
            i += 1
            continue

        # внутри кавычек
        active[i] = False
        if dialect == _POWERSHELL and ch == "`":
            # backtick экранирует следующий символ, в т.ч. кавычку
            if i + 1 < n:
                active[i + 1] = False
            i += 2
            continue
        if ch == quote:
            # PowerShell: удвоенная кавычка внутри строки — литерал
            if dialect == _POWERSHELL and i + 1 < n and command[i + 1] == quote:
                active[i + 1] = False
                i += 2
                continue
            quote = None
            i += 1
            continue
        if dialect == _POSIX and quote == '"' and ch == "\\":
            # в двойных кавычках POSIX backslash экранирует следующий символ
            if i + 1 < n:
                active[i + 1] = False
            i += 2
            continue
        i += 1
    return active


def active_mask(command: str) -> list[bool]:
    """Символ активен, если он вне кавычек хотя бы в одном диалекте."""
    posix = _mask(command, _POSIX)
    powershell = _mask(command, _POWERSHELL)
    return [a or b for a, b in zip(posix, powershell)]


def split_segments(command: str) -> list[str]:
    """Разбиение по ; | & вне кавычек (с учётом обоих диалектов).

    && и одиночный & — разделители; &1, &2, &> — часть redirect.
    """
    active = active_mask(command)
    parts: list[str] = []
    start = 0
    i, n = 0, len(command)
    while i < n:
        if not active[i]:
            i += 1
            continue
        ch = command[i]
        if ch in ";|":
            parts.append(command[start:i])
            start = i + 1
            i += 1
            continue
        if ch == "&":
            nxt = command[i + 1] if i + 1 < n else ""
            if nxt == "&":
                parts.append(command[start:i])
                start = i + 2
                i += 2
                continue
            if nxt.isdigit() or nxt == ">":
                # fd-дублирование / &> — не разделитель команд
                i += 1
                continue
            parts.append(command[start:i])
            start = i + 1
            i += 1
            continue
        i += 1
    parts.append(command[start:])
    return parts


_NULL_TARGETS = {"/dev/null", "nul", "$null"}


def _redirect_target(command: str, start: int) -> str:
    """Имя файла/устройства сразу после '>' (с учётом кавычек и пробелов)."""
    n = len(command)
    i = start
    while i < n and command[i] in " \t":
        i += 1
    quote = ""
    if i < n and command[i] in "'\"":
        quote = command[i]
        i += 1
    begin = i
    while i < n:
        ch = command[i]
        if quote:
            if ch == quote:
                break
        elif ch.isspace() or ch in "|;&)":
            break
        i += 1
    return command[begin:i]


def has_unquoted_redirect(command: str) -> bool:
    """'>' вне кавычек, кроме fd-дублирования и записи в null-устройство.

    `2>/dev/null` и `2>NUL` не считаются записью: это штатное подавление
    вывода, а не изменение файлов.
    """
    active = active_mask(command)
    n = len(command)
    for i, ch in enumerate(command):
        if ch != ">" or not active[i]:
            continue
        nxt = command[i + 1] if i + 1 < n else ""
        if nxt == "&":
            nn = command[i + 2] if i + 2 < n else ""
            if nn.isdigit():
                continue
        target_start = i + 2 if nxt in ("&", ">") else i + 1
        if _redirect_target(command, target_start).lower() in _NULL_TARGETS:
            continue
        return True
    return False


def _outside_single_quotes(command: str, dialect: str) -> list[bool]:
    """Разметка вне ОДИНАРНЫХ кавычек (двойные не скрывают подвыражения)."""
    n = len(command)
    active = [True] * n
    quote = False
    i = 0
    while i < n:
        ch = command[i]
        if not quote:
            if ch == "'":
                quote = True
                active[i] = False
                i += 1
                continue
            if dialect == _POSIX and ch == "\\":
                active[i] = False
                if i + 1 < n:
                    active[i + 1] = False
                i += 2
                continue
            if dialect == _POWERSHELL and ch == "`":
                # backtick сам остаётся активным (потенциальная подстановка),
                # экранируется только следующий символ
                if i + 1 < n:
                    active[i + 1] = False
                i += 2
                continue
            i += 1
            continue

        active[i] = False
        if ch == "'":
            if dialect == _POWERSHELL and i + 1 < n and command[i + 1] == "'":
                active[i + 1] = False
                i += 2
                continue
            quote = False
            i += 1
            continue
        i += 1
    return active


def active_outside_single_quotes(command: str) -> list[bool]:
    """Символ активен вне одинарных кавычек хотя бы в одном диалекте."""
    posix = _outside_single_quotes(command, _POSIX)
    powershell = _outside_single_quotes(command, _POWERSHELL)
    return [a or b for a, b in zip(posix, powershell)]


def has_backtick_substitution(command: str) -> bool:
    """Backtick-подстановка вне одинарных кавычек."""
    active = active_outside_single_quotes(command)
    return any(ch == "`" and active[i] for i, ch in enumerate(command))


def has_dollar_paren_substitution(command: str) -> bool:
    """$(...) вне одинарных кавычек."""
    active = active_outside_single_quotes(command)
    n = len(command)
    return any(ch == "$" and i + 1 < n and command[i + 1] == "("
               and active[i] for i, ch in enumerate(command))


def has_parenthesized_expression(command: str) -> bool:
    """'(' вне кавычек — аргумент-выражение, исполняемый PowerShell.

    Например, `Get-Item (Remove-Item C:\\x)` сначала исполняет внутреннюю
    команду, хотя сегмент начинается с read-only cmdlet'а.
    """
    active = active_mask(command)
    return any(ch == "(" and active[i] for i, ch in enumerate(command))


def has_command_substitution(command: str) -> bool:
    """$(...) или backtick вне одинарных кавычек.

    Внутри двойных кавычек bash и PowerShell всё равно исполняют
    подстановку, поэтому двойные кавычки здесь намеренно не считаются
    укрытием.
    """
    return (has_backtick_substitution(command)
            or has_dollar_paren_substitution(command))


def has_unquoted_brace(command: str) -> bool:
    """Незакавыченная '{' — scriptblock PowerShell или brace expansion."""
    active = active_mask(command)
    return any(ch == "{" and active[i] for i, ch in enumerate(command))
