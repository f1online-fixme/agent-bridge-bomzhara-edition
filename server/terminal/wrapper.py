"""Построение обёртки команды с nonce-маркером завершения.

Формат маркера: __RDY_<nonce16hex>_<rc>__

Дизайн v3 — ВСЁ В ОДНУ СТРОКУ через Invoke-Expression. Почему это критично:
многострочная посылка ложится в очередь консольного ввода, и интерактивная
команда (Read-Host, ssh с удалённым prompt'ом) мгновенно потребляет СЛЕДУЮЩУЮ
строку очереди как пользовательский ввод — маркер съедался как данные, а в
ssh-сценарии пересылался бы на удалённый хост как ответ установщику. Одна
строка = пустая очередь во время исполнения = интерактивный ввод ждёт только
человека.

Свойства:
1. Nonce генерируется локально на команду, на удалённую сторону не попадает.
2. Эхо ввода содержит литеральное ${rc} — regex требует цифр, детект на эхе
   не срабатывает.
3. Битая/неполная команда → parse error внутри IEX → catch → rc=1 с ERR-строкой
   (видимый отказ, не молчаливое проглатывание маркера).
4. IEX исполняет в текущем скоупе: переменные и cwd переживают команду.
5. Прерывание (Ctrl+C) и таймаут не зависят от маркера — их ловит watcher.
6. Приоритет rc: catch(ошибка IEX) → 1; $LASTEXITCODE (нативка была
   последней) → её код; $? (успех cmdlet'а после IEX всегда true) → 0/1.
   Обнуление $LASTEXITCODE в начале гарантирует: число там — только от
   самой команды, протухших кодов нет.
"""
from __future__ import annotations

import secrets

NONCE_LEN = 16

MARKER_RE = r"__RDY_([0-9a-f]{16})_(-?\d+)__(?=\r?\n|$)"
MARKER_ANY_RE = r"__RDY_[0-9a-f]{16}_-?\d+__"

# Типографские апострофы в PowerShell — обычные строковые кавычки; без
# нормализации они ломают обёртку Invoke-Expression (нечётное число ').
_TYPOGRAPHIC_APOSTROPHES = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'",
})


def new_nonce() -> str:
    return secrets.token_hex(NONCE_LEN // 2)


def find_marker(text: str, nonce: str) -> int | None:
    """Exit code, если в тексте есть исполненный маркер с этим nonce."""
    import re

    normalized = text.replace("\r\n", "\n")
    for m in re.finditer(MARKER_RE, normalized, re.M):
        if m.group(1) == nonce:
            return int(m.group(2))
    return None

    
def mask_markers(text: str) -> str:
    """Смыть маркеры в тексте, уходящем наружу (чат/журнал)."""
    import re

    return re.sub(MARKER_ANY_RE, "__RDY_*_0__", text)


def build_wrapped(command: str, nonce: str) -> str:
    cmd = command.strip().translate(_TYPOGRAPHIC_APOSTROPHES).replace("'", "''")
    return (
        "$LASTEXITCODE = $null; "
        "$__eap = $ErrorActionPreference; $ErrorActionPreference = 'Stop'; "
        "$__pp = $ProgressPreference; $ProgressPreference = 'SilentlyContinue'; "
        "$__bridge_ok = $true; "
        f"try {{ Invoke-Expression -Command '{cmd}' }} "
        "catch { $__bridge_ok = $false; Write-Output ('ERR: ' + $_.Exception.Message) }; "
        "$ErrorActionPreference = $__eap; $ProgressPreference = $__pp; "
        "$rc = if (-not $__bridge_ok) { 1 } "
        "elseif ($LASTEXITCODE -is [int]) { $LASTEXITCODE } "
        "elseif ($?) { 0 } else { 1 }; "
        f'Write-Output "__RDY_{nonce}_${{rc}}__"\n'
    )