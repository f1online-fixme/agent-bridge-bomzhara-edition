"""Эвристики приглашений ввода/пейджера (NEEDS_INPUT) и очистка вывода.

v0.5.10: Сохраняем ведущие отступы (indentation), чтобы YAML, Markdown
и код отображались в чате корректно. Удаляем только trailing пробелы,
префиксы BRIDGE> и служебные маркеры.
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

_PROMPT_PREFIX_RE = re.compile(r"^(?:PS [^>]{0,120}>|BRIDGE>)\s*")

# v0.5.7: отсеивание прогресс-баров
_PROGRESS_LINE_RE = re.compile(
    r"^\[\s*(Выполнено|Completed|Processing|Идёт обработка)\s*\d+/\d+\+?\s*\]\s*$",
    re.I,
)
_PROGRESS_TAIL_RE = re.compile(
    r"\[\s*(Выполнено|Completed|Processing|Идёт обработка)\s*\d+/\d+\+?\s*\]"
)

# v0.5.6: удаление маркера __RDY_ даже в конце строки
_MARKER_STRIP_RE = re.compile(r"__RDY_(?:[0-9a-f]{16}|\*)_-?\d+__")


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
    """Схлопывает \\r-перезаписи одной видимой строки."""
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
    
    v0.5.10: Сохраняем ведущие отступы (indentation).
    """
    out: list[str] = []
    wrapper_flat = ""
    if nonce:
        from .wrapper import build_wrapped
        wrapper_flat = "".join(build_wrapped(command, nonce).split())
    echo_pos = 0
    in_echo = True
    
    for ln in _collapse_cr(piece.replace("\r\n", "\n")).split("\n"):    
        # Убираем \r на всякий случай
        ln = ln.replace("\r", "")
        
        # Полностью пустые строки (только пробелы) пропускаем
        if not ln.strip():
            continue
            
        s = ln
        
        # 1) Маркер __RDY_ (даже приклеенный к концу)
        if s.strip().startswith("__RDY_"):
            continue
        s = _MARKER_STRIP_RE.sub("", s).rstrip()
        if not s.strip():
            continue

        # 2) Прогресс-бары
        if _PROGRESS_LINE_RE.match(s.strip()):
            continue
        s = _PROGRESS_TAIL_RE.sub("", s).rstrip()
        if not s.strip():
            continue

        # 3) Префиксы BRIDGE> / PS >; отдельная строка ">>" — продолжение
        # ввода, но ">> quoted text" — реальные данные и не срезается.
        if s.strip() == ">>":
            continue
        s = _PROMPT_PREFIX_RE.sub("", s)
        if not s.strip():
            continue
            
        if s.strip().startswith("^C"):
            s = s.replace("^C", "", 1)
            if not s.strip():
                continue
                
        flat = "".join(s.split())
        
        # 4) Эхо-зона
        if in_echo and wrapper_flat:
            if wrapper_flat[echo_pos:echo_pos + len(flat)] == flat:
                echo_pos += len(flat)
                continue
            in_echo = False
            
        # 5) Структурные куски обёртки
        if flat == "$LASTEXITCODE=$null":
            continue
        if flat.startswith("$rc=if") and "__RDY_" in flat:
            continue
            
        # Сохраняем leading spaces, убираем только trailing
        out.append(s.rstrip())
        
    # 6) Срез эха команды с головы
    cmd_flat = "".join(command.split())
    while out:
        f = "".join(out[0].split())
        # Только точное эхо команды. Подстрочное совпадение (`ls` в `pools`)
        # съедало реальный вывод.
        if cmd_flat and f == cmd_flat:
            out.pop(0)
        else:
            break
    return out