"""Эвристики приглашений ввода/пейджера (NEEDS_INPUT) и очистка вывода.

Эвристики — подсказки оператору, не автоматика: любое решение — за человеком.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class InputGuess:
    kind: str   # confirm | password | pager | free_text
    line: str


_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("pager",    re.compile(r"\(END\)\s*$")),
    ("pager",    re.compile(r"--\s*More\s*--\s*$")),
    ("confirm",  re.compile(r"\[[YyNn]\s*/\s*[YyNn]\]\s*:?\s*$")),
    ("confirm",  re.compile(r"\([Yy]\s*/\s*[Nn]\)\s*:?\s*$")),
    ("confirm",  re.compile(r"\(\s*yes\s*/\s*no(?:\s*/\s*\w+)?\s*\)\s*:?\s*$", re.I)),
    ("confirm",  re.compile(r"\bare you sure\b", re.I)),
    ("password", re.compile(r"\bpassword\s*:\s*$", re.I)),
    ("password", re.compile(r"\bpassphrase\s*:?\s*$", re.I)),
    ("free_text", re.compile(r"\benter\b[^:\n]{0,60}:\s*$", re.I)),
    ("free_text", re.compile(r"\?\s*$")),
]


_PROMPT_PREFIX_RE = re.compile(r"^(?:PS [^>]{0,120}>|BRIDGE>|>>)\s*")

_PROGRESS_LINE_RE = re.compile(
    r"^\[\s*(Выполнено|Completed|Processing|Идёт обработка)\s*\d+/\d+\+?\s*\]\s*$",
    re.I,
)

_PROGRESS_TAIL_RE = re.compile(
    r"\[\s*(Выполнено|Completed|Processing|Идёт обработка)\s*\d+/\d+\+?\s*\]"
)


def guess_prompt(tail: str) -> InputGuess | None:
    lines = [ln.strip() for ln in tail.replace("\r\n", "\n").split("\n") if ln.strip()]
    if not lines:
        return None
    last = lines[-1]
    for kind, rx in _PATTERNS:
        if rx.search(last):
            return InputGuess(kind, last)
    return None


def _collapse_cr(text: str) -> str:
    """Схлопывает \\r-перезаписи одной видимой строки (прогресс-бары
    Write-Progress и построчная допечатка некоторых консольных утилит вроде
    wmic) до последнего НЕПУСТОГО состояния — а не буквально последнего
    сегмента. Иначе завершающий '\\r' без содержимого после него (просто
    возврат курсора перед следующей операцией, без новой печати) стирал бы
    уже напечатанные реальные данные этой строки целиком."""
    out_lines = []
    for ln in text.split("\n"):
        if "\r" not in ln:
            out_lines.append(ln)
            continue
        segments = ln.split("\r")
        chosen = next((seg for seg in reversed(segments) if seg.strip()), "")
        out_lines.append(chosen)
    return "\n".join(out_lines)


def clean_output(piece: str, command: str, nonce: str | None = None) -> list[str]:
    """Строки вывода без эха ввода, промптов, маркеров и обвязки обёртки.

    Эхо обёртки определяется ПРЕФИКС-ПРОХОДОМ: строки в начале piece, чьи
    плоские тексты посимвольно продолжают wrapper_flat, — это рендер ввода
    (conhost режет длинную строку по ширине экрана). Первая несовпадающая
    строка закрывает эхо-зону: дальше фрагментный фильтр НЕ применяется —
    иначе съедался бы легитимный вывод, совпадающий с подстрокой обёртки
    (например, выведенный секрет: wrapper_flat содержит подставленную команду).
    """
    out: list[str] = []
    wrapper_flat = ""
    if nonce:
        from .wrapper import build_wrapped
        wrapper_flat = "".join(build_wrapped(command, nonce).split())
    echo_pos = 0        # сколько символов wrapper_flat уже объяснено эхом
    in_echo = True      # эхо-зона — только начало piece
    for ln in _collapse_cr(piece.replace("\r\n", "\n")).split("\n"):    
        s = ln.strip()
        if not s:
            continue
        if s.startswith("__RDY_"):
            continue
        s = _PROMPT_PREFIX_RE.sub("", s).strip()
        if not s:
            continue
        if s.startswith("^C"):
            s = s[2:].strip()
            if not s:
                continue
        # Write-Progress от cmdlet'ов (локальных и удалённых через Invoke-Command)
        # ConPTY рендерит его как обычный текст; убираем и строки-бары целиком,
        # и бары как суффикс к полезной строке
        if _PROGRESS_LINE_RE.match(s):
            continue
        s = _PROGRESS_TAIL_RE.sub("", s).rstrip()
        if not s:
            continue
        flat = "".join(s.split())
        # 1) префикс-проход имеет приоритет над структурными правилами:
        #    эхо-фрагменты обёртки содержат "$__bridge_ok" и пр., но съедаться
        #    должны через walk (с продвижением echo_pos), не коротким матчем
        if in_echo and wrapper_flat:
            if wrapper_flat[echo_pos:echo_pos + len(flat)] == flat:
                echo_pos += len(flat)
                continue
            in_echo = False   # первая строка не-эха
        # 2) структурные куски обёртки — страховка (вызовы без nonce, хвосты)
        if flat == "$LASTEXITCODE=$null":
            continue
        if "__bridge_ok" in flat or "__eap" in flat:
            continue
        if flat.startswith("$rc=if") and "__RDY_" in flat:
            continue
        out.append(s)
    # 3) срез эха команды с головы (совместимость со старыми кейсами)
    cmd_flat = "".join(command.split())
    while out:
        f = "".join(out[0].split())
        if cmd_flat and cmd_flat in f:
            out.pop(0)
        else:
            break
    return out