"""Очередь подтверждений (AWAITING_APPROVAL): команды и доставка файлов."""
from __future__ import annotations

import re
import threading
import time
import uuid
import secrets
from collections import OrderedDict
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
    attempts: int = 0               # неверные вводы пина


class ApprovalStore:
    MAX_PENDING = 1000
    MAX_PIN_ATTEMPTS = 5
    MAX_LOCKED = 1000

    def __init__(self, mask_fn=None):
        self._mask = mask_fn or (lambda s, a=None: s)
        self._lock = threading.Lock()
        self._pending: dict[str, Pending] = {}
        # id карточек, заблокированных после перебора пина: карточки уже нет,
        # но повторные попытки должны получать отказ, а не «already_done».
        self._locked: OrderedDict[str, float] = OrderedDict()

    def add(self, raw: str, item=None, kind: str = "cmd",
            rewritten_masked: str | None = None,
            bypass_soft: bool = False) -> Pending:
        if rewritten_masked is None:
            if item:
                # v0.5.11: маскируем только те секреты, что есть в item.rewritten
                aliases = set(re.findall(r"\{\{([A-Za-z0-9_]+)\}\}", item.rewritten))
                rewritten_masked = self._mask(item.rewritten, aliases)
            else:
                rewritten_masked = ""

        p = Pending(
            id=f"apr_{uuid.uuid4().hex[:10]}",
            # 4 цифры: 10 000 вариантов вместо 100, чтобы пин не подбирался
            # перебором за считанные секунды.
            code=f"{secrets.randbelow(10000):04d}",
            raw=raw,
            item=item,
            rewritten_masked=rewritten_masked,
            tier=item.tier if item else ("write" if kind == "file" else "unknown"),
            action=item.action if item else "confirm_id",
            rule=item.rule if item else f"kind:{kind}",
            kind=kind,
            bypass_soft=bypass_soft,
        )
        with self._lock:
            self._pending[p.id] = p
            # Ограничиваем очередь: старые карточки вытесняются, иначе
            # поток запросов может держать в памяти неограниченный объём.
            while len(self._pending) > self.MAX_PENDING:
                oldest = min(self._pending.values(),
                             key=lambda x: x.created).id
                self._pending.pop(oldest, None)
        return p

    def get(self, approval_id: str) -> Pending | None:
        with self._lock:
            return self._pending.get(approval_id)

    def pop(self, approval_id: str) -> Pending | None:
        with self._lock:
            return self._pending.pop(approval_id, None)
    
    def add_back(self, p: Pending) -> None:
        with self._lock:
            self._pending[p.id] = p

    def lock(self, p: Pending) -> None:
        """Убрать карточку и запомнить id как заблокированную."""
        with self._lock:
            self._pending.pop(p.id, None)
            self._locked[p.id] = time.time()
            while len(self._locked) > self.MAX_LOCKED:
                self._locked.popitem(last=False)

    def is_locked(self, approval_id: str) -> bool:
        with self._lock:
            return approval_id in self._locked

    def update(self, approval_id: str, raw: str, item) -> Pending | None:
        with self._lock:
            p = self._pending.get(approval_id)
            if not p:
                return None
            p.raw = raw
            p.item = item
            # v0.5.11: маскируем только плейсхолдеры из новой команды
            aliases = set(re.findall(r"\{\{([A-Za-z0-9_]+)\}\}", item.rewritten))
            p.rewritten_masked = self._mask(item.rewritten, aliases)
            p.tier, p.action, p.rule = item.tier, item.action, item.rule
            p.edited = True
            return p

    def clear(self) -> int:
        with self._lock:
            n = len(self._pending)
            self._pending.clear()
            self._locked.clear()
            return n

    def view(self) -> list[dict]:
        with self._lock:
            items = sorted(self._pending.values(), key=lambda p: p.created)
            return [{
                "id": p.id, "code": p.code, "raw": self._mask(p.raw),
                "target": (p.item.target_name if p.item else "local"),
                "rewritten": p.rewritten_masked,
                "tier": p.tier, "action": p.action, "rule": p.rule,
                "kind": p.kind,
                "created": p.created, "edited": p.edited,
                "bypass_soft": p.bypass_soft,
            } for p in items]