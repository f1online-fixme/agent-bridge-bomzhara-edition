"""Очередь подтверждений (AWAITING_APPROVAL): команды и доставка файлов.

code — 2 десятичные цифры, крупно на карточке; для confirm_id человек обязан
ввести его вручную. Смысл пина — заставить оператора осмысленно посмотреть
на карточку перед подтверждением, а не быть криптографическим барьером:
эндпоинт и так требует валидный bridge-токен, без которого до пина всё равно
не достучаться.

ВАЖНО: code НЕ уникален. Возможных значений всего 100 (00..99), коллизии
ожидаемы и допустимы. Уникален только id (apr_<uuid10hex>) — он же
используется для адресации карточки в API.

bypass_soft: карточка создана при активном BYPASS soft — оператор уже принял
риск, включая режим. Пин для неё не запрашивается, единственный барьер —
кнопка «Выполнить». Флаг фиксируется в момент создания карточки и не
меняется задним числом.

kind: "cmd" | "file" (у file — meta+content в памяти).
"""

from __future__ import annotations

import threading
import time
import uuid
import secrets
from dataclasses import dataclass, field


@dataclass
class Pending:
    id: str
    code: str
    raw: str
    item: object | None
    rewritten_masked: str
    tier: str
    action: str
    rule: str
    kind: str = "cmd"
    created: float = field(default_factory=time.time)
    edited: bool = False
    meta: dict = field(default_factory=dict)
    content: str | None = None      # только для kind="file", в памяти до решения
    bypass_soft: bool = False       # карточка создана при активном bypass soft —
                                    # пин не требуется, только кнопка «Выполнить»


class ApprovalStore:
    def __init__(self, mask_fn=None):
        self._mask = mask_fn or (lambda s: s)
        self._lock = threading.Lock()
        self._pending: dict[str, Pending] = {}

    def add(self, raw: str, item=None, kind: str = "cmd",
            rewritten_masked: str | None = None,
            bypass_soft: bool = False) -> Pending:
        p = Pending(
            id=f"apr_{uuid.uuid4().hex[:10]}",
            code=f"{secrets.randbelow(100):02d}",            
            raw=raw,
            item=item,
            rewritten_masked=rewritten_masked if rewritten_masked is not None
                             else (self._mask(item.rewritten) if item else ""),
            tier=item.tier if item else ("write" if kind == "file" else "unknown"),
            action=item.action if item else "confirm_id",
            rule=item.rule if item else f"kind:{kind}",
            kind=kind,
            bypass_soft=bypass_soft,
        )
        with self._lock:
            self._pending[p.id] = p
        return p

    def get(self, approval_id: str) -> Pending | None:
        with self._lock:
            return self._pending.get(approval_id)

    def pop(self, approval_id: str) -> Pending | None:
        with self._lock:
            return self._pending.pop(approval_id, None)
    
    def add_back(self, p: Pending) -> None:
        """Вернуть карточку в очередь (неверный пин / terminal busy) — не терять."""
        with self._lock:
            self._pending[p.id] = p    

    def update(self, approval_id: str, raw: str, item) -> Pending | None:
        with self._lock:
            p = self._pending.get(approval_id)
            if not p:
                return None
            p.raw = raw
            p.item = item
            p.rewritten_masked = self._mask(item.rewritten)
            p.tier, p.action, p.rule = item.tier, item.action, item.rule
            p.edited = True
            return p

    def clear(self) -> int:
        with self._lock:
            n = len(self._pending)
            self._pending.clear()
            return n

    def view(self) -> list[dict]:
        with self._lock:
            items = sorted(self._pending.values(), key=lambda p: p.created)
            return [{
                "id": p.id, "code": p.code, "raw": p.raw,
                "target": (p.item.target_name if p.item else "local"),
                "rewritten": p.rewritten_masked,
                "tier": p.tier, "action": p.action, "rule": p.rule,
                "kind": p.kind,
                "created": p.created, "edited": p.edited,
                "bypass_soft": p.bypass_soft,
            } for p in items]