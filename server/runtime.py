"""Состояние и сервисы agent-bridge.

Здесь живёт всё, что переиспользуется HTTP-роутами и не привязано к FastAPI:
шина событий, BYPASS, история, очередь @all, контекст приложения, вспомогательные
функции (исполнение, политика bypass, файловые карточки, форматирование ответов).

Модуль не импортирует FastAPI на уровне модуля. Контекст `ctx` заполняется
в lifespan из server/main.py. Роуты из main.py читают состояние через `ctx.*`.

v0.4.5:
- _publish_exec_done_if_terminal формирует reply_text САМ, а не принимает
  снаружи. Раньше был race: handle_jobs формировал pending-reply (RUNNING),
  звал publish, но к моменту вызова rec.state уже мог стать DONE → функция
  публиковала exec_done, внутри которого был RUNNING-заголовок, и content.js
  его не автоотправлял. Теперь reply формируется ПОСЛЕ проверки terminal.
- handle_jobs(op=wait) при уже-терминальном состоянии пишет журнал
  (event=jobs_wait_terminal_already) — раньше была дырка в аудите.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, Field

from server.router.pipeline import Pipeline
from server.router.policy import SessionStats
from server.router.secrets import SecretError, SecretVault
from server.router.targets import TargetRegistry
from server.state.journal import Journal
from server.state.runner import TERMINAL_STATES, ExecRunner
from server.state.store import ApprovalStore
from server.terminal.session import TerminalSession

# ============================== Контекст приложения ==========================
class RuntimeCtx:
    def __init__(self):
        self.cfg = None
        self.journal = None
        self.paused = False
        self.session = None
        self.vault = None
        self.pipeline = None
        self.stats = None
        self.registry = None
        self.approvals = None
        self.runner = None
        self.bus = None
        self.adapters = {}
        self.bypass = None
        self.history = None
        self.all_queue = None
        # v0.4.5-fix: exec_done_published через __init__, а не field() —
        # RuntimeCtx не @dataclass, field(default_factory=...) вернул бы
        # объект Field, у которого нет метода .add().
        self.exec_done_published = set()


ctx = RuntimeCtx()


# ================================ EventBus ====================================
class EventBus:
    """Outbox событий для подписчиков (SSE-legacy + SW-поллинг events_since).

    capacity=10000 — запас на ~4 часа непрерывной активности. Раньше было
    2000 (~50 мин). Если SW/вкладка отстаёт дольше — старые события вытесняются
    из буфера и клиент их молча теряет (since возвращает то, что осталось)."""
    def __init__(self, capacity: int = 10000):
        self._events: list[tuple[int, dict]] = []
        self._next_id = 1
        self._lock = threading.Lock()
        self._capacity = capacity
        self._event = threading.Event()

    def publish(self, kind: str, **data) -> int:
        with self._lock:
            eid = self._next_id
            self._next_id += 1
            self._events.append((eid, {"id": eid, "kind": kind, **data, "ts": time.time()}))
            if len(self._events) > self._capacity:
                self._events = self._events[-self._capacity:]
        self._event.set()
        return eid

    def since(self, last_id: int) -> list[dict]:
        with self._lock:
            return [e for eid, e in self._events if eid > last_id]

    def wait(self, timeout: float) -> None:
        self._event.wait(timeout)
        self._event.clear()


# =============================== BypassState ==================================
class BypassState:
    """Режим BYPASS: команды без подтверждений.
    soft — всё авто, отчёты ждут Enter оператора (destructive/prod — карточка без пина).
    full — полная автономия: авто-отправка отчётов в чат.
    counter — только для отображения оператору. НИЧЕГО не останавливает."""
    def __init__(self):
        self.active = False
        self.level = "off"
        self.prod_ok = False
        self.started = 0.0
        self.counter = 0

    def on(self, level: str, prod_ok: bool) -> None:
        self.active = True
        self.level = level
        # v0.4.6: prod_ok имеет смысл ТОЛЬКО для full. В soft подтверждение
        # destructive/prod-команд делается карточкой (без пина) — там prod_ok
        # ничего не разрешает. Форсим False, чтобы UI и журнал не путали
        # "soft" и "soft+prod".
        self.prod_ok = prod_ok if level == "full" else False
        self.started = time.time()
        self.counter = 0

    def off(self) -> None:
        self.active = False
        self.level = "off"
        self.prod_ok = False
        self.counter = 0

    def tick(self) -> None:
        self.counter += 1


# ================================= History ====================================
class History:
    """История команд для панели: append-only JSONL + in-memory хвост."""
    def __init__(self, log_dir: Path, capacity: int = 500):
        self._path = log_dir / "history.jsonl"
        self._cap = capacity
        self._items: list[dict] = []
        self._lock = threading.Lock()
        try:
            if self._path.exists():
                with self._path.open("r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            self._items.append(json.loads(line))
                        except json.JSONDecodeError:
                            continue
                self._items = self._items[-self._cap:]
        except OSError as e:
            print(f"[bridge] History: не удалось прочитать {self._path}: {e}")

    def add(self, rec: dict) -> None:
        rec = {**rec,
               "ts": time.time(),
               "id": f"h_{int(time.time()*1000):x}",
               "date": time.strftime("%d.%m.%Y %H:%M")}
        with self._lock:
            self._items.append(rec)
            self._items = self._items[-self._cap:]
            try:
                with self._path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            except OSError:
                pass

    def view(self, q: str | None = None, limit: int = 150) -> list[dict]:
        with self._lock:
            items = list(reversed(self._items))
        if q:
            ql = q.lower()
            items = [x for x in items if ql in (x.get("raw") or "").lower()]
        return items[:limit]

    def clear_view(self) -> None:
        with self._lock:
            self._items = []


# ================================= AllQueue ===================================
class AllQueue:
    """Последовательное исполнение @all-планов. Один активный прогон."""
    def __init__(self):
        self._lock = asyncio.Lock()

    async def run(self, plan, approved: bool, wait_seconds: int) -> list[dict]:
        async with self._lock:
            results = []
            vault: SecretVault = ctx.vault
            runner: ExecRunner = ctx.runner
            for item in plan.items:
                try:
                    command = vault.resolve(item.rewritten)
                except SecretError as e:
                    results.append({"target": item.target_name, "error": str(e)})
                    continue
                if runner.busy():
                    results.append({"target": item.target_name, "error": "terminal busy"})
                    break
                if not ctx.session.is_alive():
                    results.append({"target": item.target_name,
                                    "error": "shell-сессия мертва — нужен перезапуск сервера"})
                    break
                exec_id = runner.start(command, raw=plan.raw)
                if ctx.bypass.active:
                    ctx.bypass.tick()
                ctx.journal.append({"event": "route", "exec_id": exec_id,
                                    "raw": plan.raw, "target": item.target_name,
                                    "tier": item.tier, "action": item.action,
                                    "approved": approved})
                rec = await _wait_terminal(runner, exec_id, wait_seconds)
                view = rec_view(rec, vault)
                ctx.stats.record(plan.raw, view["exit_code"])
                ctx.history.add({"raw": plan.raw, "target": item.target_name,
                                 "state": view["state"], "exit_code": view["exit_code"],
                                 "tier": item.tier})
                results.append({"target": item.target_name, "state": view["state"],
                                "exit_code": view["exit_code"],
                                "tail": _chat_tail(view["output_tail"])})
            ctx.bus.publish("all_done", results=results)
            return results


# ============================== Pydantic-модели ===============================
class StatsResetRequest(BaseModel):
    pass


class ExecRequest(BaseModel):
    raw: str = Field(min_length=1, max_length=8000)
    wait_seconds: int = Field(default=0, ge=0, le=120)


class TypeRequest(BaseModel):
    text: str = Field(min_length=0, max_length=4000)
    submit: bool = False


class ApproveRequest(BaseModel):
    id: str
    typed: str | None = None
    wait_seconds: int = Field(default=0, ge=0, le=120)


class RejectRequest(BaseModel):
    id: str


class EditRequest(BaseModel):
    id: str
    raw: str = Field(min_length=1, max_length=8000)


class FileRequest(BaseModel):
    target: str = "local"
    path: str = Field(min_length=3, max_length=500)
    content: str = Field(max_length=2_000_000)


class HeartbeatRequest(BaseModel):
    adapter: str = Field(min_length=1, max_length=32)
    selectors_ok: bool
    url: str = Field(default="", max_length=500)


class BypassRequest(BaseModel):
    level: str = Field(pattern="^(soft|full)$")
    prod_ok: bool = False


class ExtCommandRequest(BaseModel):
    raw: str = Field(min_length=1, max_length=8000)
    msg_hash: str = Field(min_length=1, max_length=64)
    url: str = Field(default="", max_length=500)
    adapter: str = Field(default="zai", max_length=32)


class ExtExecRequest(ExtCommandRequest):
    wait_seconds: int = Field(default=60, ge=0, le=60)


class ExtFileRequest(BaseModel):
    path: str = Field(min_length=3, max_length=500)
    content: str = Field(max_length=2_000_000)
    url: str = Field(default="", max_length=500)


# ====================== Файловые карточки (валидация + create) ===============
_ABS_PATH_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")
_BAD_PATH_CHARS = set('<>"|?*\x00')


class FileValidationError(Exception):
    pass


def _create_file_approval(path: str, content: str, source: str | None = None):
    """Общая валидация пути + создание карточки подтверждения для доставки
    файла — /api/file и /ext/file делали это дословно одинаково."""
    p = path.strip().strip('"')
    if _BAD_PATH_CHARS.intersection(p) or not _ABS_PATH_RE.match(p):
        raise FileValidationError(f"нужен абсолютный путь без спецсимволов: {p}")
    if Path(p).is_dir():
        raise FileValidationError(f"путь указывает на существующий каталог: {p}")
    existed = Path(p).exists()
    sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
    bp = ctx.bypass
    bypass_soft = bp.active and bp.level == "soft"
    ap = ctx.approvals.add(
        raw=f"@file {p}", item=None, kind="file",
        rewritten_masked=(f"{p}\n{len(content)} символов · sha256 {sha[:12]}…\n"
                          + ("ПЕРЕЗАПИСЬ — бэкап будет создан" if existed else "новый файл")),
        bypass_soft=bypass_soft,
    )
    ap.content = content
    ap.meta = {"path": p, "existed": existed, "sha256": sha}
    ctx.history.add({"raw": f"@file {p}", "target": "local",
                     "state": "awaiting", "action": "confirm_id",
                     "tier": "file"})
    journal_event = {"event": "approval_created", "approval_id": ap.id,
                     "kind": "file", "raw": f"@file {p}", "target": "local",
                     "tier": "write", "action": "confirm_id"}
    if source:
        journal_event["source"] = source
    ctx.journal.append(journal_event)
    return ap


# ========================== Представление и форматирование ====================
def rec_view(r, vault: SecretVault) -> dict:
    return {
        "id": r.id, "command": vault.mask(r.command), "state": r.state,
        "exit_code": r.exit_code, "prompt_hint": r.prompt_hint,
        "output_tail": r.output_tail,
        "created": r.created, "finished": r.finished,
    }


def _chat_tail(output_tail: str) -> str:
    """Единая обрезка вывода для показа в composer чата — голова+хвост с
    индикацией объёма пропущенного."""
    out_cfg = ctx.cfg["output"]
    max_chars = out_cfg.get("chat_max_chars", 1500)
    head_chars = out_cfg.get("chat_head_chars", 700)
    tail = (output_tail or "(нет вывода)").strip()
    if len(tail) > max_chars:
        omitted = len(tail) - 2 * head_chars
        tail = f"{tail[:head_chars]}\n… [пропущено {omitted} симв.] …\n{tail[-head_chars:]}"
    return tail


def _short_cmd(command: str) -> str:
    """Команда в ответе чата — одной строкой-отрывком."""
    limit = ctx.cfg["output"].get("chat_cmd_chars", 80)
    one = " ".join((command or "").split())
    return one if len(one) <= limit else one[:limit].rstrip() + " ..."


def _format_chat_reply(target: str, command: str, exit_code, output_tail: str, ok: bool = True) -> str:
    """Единое форматирование ответа в composer чата при завершении команды."""
    return f"❯ {_short_cmd(command)}\nexit {exit_code}\n─\n{_chat_tail(output_tail)}"


def _format_terminal_reply(rec, view: dict) -> str:
    """v0.4.5: сборка финального reply для exec_done. Используется в
    _publish_exec_done_if_terminal — там reply формируется ПОСЛЕ проверки
    rec.state, чтобы не протащить pending-заголовок RUNNING."""
    display_cmd = rec.raw or rec.command
    return (f"❯ {_short_cmd(display_cmd)}\n"
            f"exit {view['exit_code']}\n"
            f"─\n{_chat_tail(view['output_tail'])}")


def format_pending_reply(command: str, view: dict, exec_id: str,
                         waited_seconds: int) -> str:
    """Формат ответа модели, когда команда НЕ завершилась за waited_seconds.

    Показываем общее время с момента старта команды (rec.created), чтобы
    модель понимала, «долго ли уже идёт». Различаем RUNNING и NEEDS_INPUT."""
    cmd_short = _short_cmd(command)
    tail = _chat_tail(view.get("output_tail") or "(нет вывода)")
    state = view.get("state") or "RUNNING"

    created = view.get("created")
    total = int(time.time() - created) if created else None

    if state == "NEEDS_INPUT":
        hint = view.get("prompt_hint") or "(подсказка не распознана)"
        total_line = f" · с запуска {total}с" if total is not None else ""
        return (
            f"❯ {cmd_short}\n"
            f"⏸ NEEDS_INPUT · id {exec_id}{total_line}\n"
            f"─ подсказка: {hint}\n"
            f"─ последние 30 строк:\n{tail}\n"
            f"─\n"
            f"⚙ Команда ждёт интерактивный ввод.\n"
            f"   1) Ответить: @local jobs type {exec_id} Y\n"
            f"   2) Отменить и перезапустить без интерактива:\n"
            f"      @local jobs kill {exec_id}\n"
            f"      silent-флаги: /S, -y, --quiet, -Quiet"
        )

    total_line = f" · с запуска {total}с" if total is not None else ""
    return (
        f"❯ {cmd_short}\n"
        f"⏳ RUNNING · ждали {waited_seconds}с{total_line} · id {exec_id}\n"
        f"─ последние 30 строк:\n{tail}\n"
        f"─\n"
        f"⚙ Команда ещё выполняется.\n"
        f"   Статус:    @local jobs status {exec_id}\n"
        f"   Ждать 60с: @local jobs wait {exec_id}\n"
        f"   Прервать:  @local jobs kill {exec_id}"
    )


# ============================ План и политика BYPASS ==========================
def _raw_of(req: ExecRequest) -> str:
    from fastapi import HTTPException
    raw = req.raw.strip()
    if not raw:
        raise HTTPException(422, "пустая команда")
    return raw


def _plan_or_422(raw: str):
    from fastapi import HTTPException
    plan = ctx.pipeline.plan(raw)
    if plan.issues:
        raise HTTPException(422, detail={
            "issues": [{"code": i.code, "message": i.message} for i in plan.issues]})
    return plan


def _lookup_target(name: str):
    reg = getattr(ctx, "registry", None)
    return reg.lookup(name) if reg else None


def _is_prod_target(name: str) -> bool:
    t = _lookup_target(name)
    return bool(t and "prod" in (t.tags or ()))


def is_destructive_item(item) -> bool:
    return item.tier == "destructive"


def bypass_allows(item) -> bool:
    """Политика BYPASS: что исполняется без подтверждений.
    soft: всё, кроме destructive и prod-целей.
    full: всё; prod — только с prod_ok."""
    bp = ctx.bypass
    if not bp.active:
        return False
    if is_destructive_item(item):
        return bp.level == "full"
    if _is_prod_target(item.target_name):
        return bp.level == "full" and bp.prod_ok
    return True


# ================================== Execute ===================================
async def execute(raw: str, item, approved: bool, wait_seconds: int = 0):
    """Путь исполнения: resolve секретов → старт → журнал → ожидание."""
    from fastapi import HTTPException
    vault: SecretVault = ctx.vault
    try:
        command = vault.resolve(item.rewritten)
    except SecretError as e:
        raise HTTPException(422, str(e))
    runner: ExecRunner = ctx.runner
    if runner.busy():
        raise HTTPException(409, f"terminal busy: {runner.current_id}")
    if not ctx.session.is_alive():
        raise HTTPException(503, "shell-сессия мертва — нужен перезапуск сервера")
    exec_id = runner.start(command, raw=raw)
    if ctx.bypass.active:
        ctx.bypass.tick()
    ctx.journal.append({
        "event": "route", "exec_id": exec_id, "raw": raw,
        "target": item.target_name, "tier": item.tier,
        "action": item.action, "rule": item.rule, "approved": approved,
    })
    deadline = time.monotonic() + wait_seconds
    while wait_seconds > 0 and time.monotonic() < deadline:
        if runner.records[exec_id].state in TERMINAL_STATES:
            break
        await asyncio.sleep(0.2)
    view = rec_view(runner.records[exec_id], vault)
    ctx.stats.record(raw, view["exit_code"])
    ctx.history.add({"raw": raw, "target": item.target_name,
                     "state": view["state"], "exit_code": view["exit_code"],
                     "tier": item.tier})
    if view["state"] in TERMINAL_STATES:
        ctx.exec_done_published.add(exec_id)
    return view


async def _wait_terminal(runner, exec_id: str, wait_seconds: int):
    deadline = asyncio.get_event_loop().time() + wait_seconds
    while asyncio.get_event_loop().time() < deadline:
        if runner.records[exec_id].state in TERMINAL_STATES:
            break
        await asyncio.sleep(0.2)
    return runner.records[exec_id]


# ============================== ext-дедуп =====================================
_ext_seen: "OrderedDict[tuple, None]" = OrderedDict()
_ext_lock = threading.Lock()


def ext_dedup(msg_hash: str) -> bool:
    key = (msg_hash, int(time.time() // 90))
    with _ext_lock:
        if key in _ext_seen:
            return True
        _ext_seen[key] = None
        while len(_ext_seen) > 400:
            _ext_seen.popitem(last=False)
    return False


# ============================= jobs-команды ===================================
# Синтаксис: @<любой-target> jobs <op> <exec_id> [arg...]
_JOBS_RE = re.compile(
    r"^(?:@(?P<target>[a-z0-9_]+)\s+)?jobs\s+"
    r"(?P<op>status|wait|type|kill)\s+"
    r"(?P<exec_id>cmd_[a-f0-9]{10})"
    r"(?:\s+(?P<arg>.*))?$",
    re.IGNORECASE | re.DOTALL,
)


def is_jobs_command(raw: str) -> re.Match | None:
    """Возвращает re.Match, если raw — валидная jobs-команда, иначе None."""
    return _JOBS_RE.match((raw or "").strip())


def _jobs_status_reply(rec, exec_id: str, waited_seconds: int = 0):
    """Формат ответа для jobs status / jobs wait.

    Возвращает (view, reply). Для завершённой — формат chat_reply с raw
    из rec.raw; для незавершённой — pending-формат.
    """
    view = rec_view(rec, ctx.vault)
    display_cmd = rec.raw or rec.command
    if rec.state in TERMINAL_STATES:
        reply = _format_terminal_reply(rec, view)
    else:
        reply = format_pending_reply(display_cmd, view, exec_id, waited_seconds)
    return view, reply


def _publish_exec_done_if_terminal(rec, adapter: str) -> bool:
    """v0.4.5: публикует exec_done только если команда терминальна.

    reply_text формируется ЗДЕСЬ — после проверки rec.state. Это устраняет
    race: снаружи pending-reply мог быть сформирован до того, как rec.state
    стал терминальным, и тогда exec_done уносил бы в шину RUNNING-заголовок.

    Защита от дублей: ctx.exec_done_published.
    """
    if rec.state not in TERMINAL_STATES:
        return False
    if rec.id in ctx.exec_done_published:
        return False
    ctx.exec_done_published.add(rec.id)
    view = rec_view(rec, ctx.vault)
    reply_text = _format_terminal_reply(rec, view)
    ctx.bus.publish("exec_done",
                    source="jobs",
                    adapter=adapter,
                    exec_id=rec.id,
                    raw=rec.raw or rec.command,
                    state=view["state"],
                    exit_code=view["exit_code"],
                    output_tail=view["output_tail"],
                    reply_text=reply_text)
    return True


async def handle_jobs(op: str, exec_id: str, arg: str,
                      adapter: str) -> dict:
    """Обработчик @<target> jobs <op> <exec_id> [arg].

    Возвращает dict в формате /ext/exec: {ok, executed, reply_text, ...}.
    """
    runner: ExecRunner = ctx.runner
    rec = runner.records.get(exec_id)
    if not rec:
        ctx.journal.append({"event": "jobs_miss", "op": op,
                            "exec_id": exec_id, "adapter": adapter})
        return {"ok": False, "executed": False,
                "reply_text": f"[bridge] ✗ неизвестный exec_id: {exec_id}"}

    is_current = (runner.current_id == exec_id)
    op_l = op.lower()
    op_label = "@local"

    # ---- status ----
    if op_l == "status":
        view, reply = _jobs_status_reply(rec, exec_id, waited_seconds=0)
        _publish_exec_done_if_terminal(rec, adapter)
        ctx.journal.append({"event": "jobs_status", "exec_id": exec_id,
                            "adapter": adapter, "state": view["state"]})
        return {"ok": True, "executed": False, "exec_id": exec_id,
                "state": view["state"], "reply_text": reply}

    # ---- wait ----
    if op_l == "wait":
        try:
            sec = int((arg or "").strip() or "60")
        except ValueError:
            sec = 60
        sec = max(1, min(sec, 60))

        # Команда УЖЕ завершена к моменту вызова — быстрый путь.
        if rec.state in TERMINAL_STATES:
            view, reply = _jobs_status_reply(rec, exec_id, waited_seconds=0)
            published = _publish_exec_done_if_terminal(rec, adapter)
            ctx.journal.append({"event": "jobs_wait_terminal_already",
                                "exec_id": exec_id, "adapter": adapter,
                                "state": view["state"],
                                "exec_done_published": published})
            return {"ok": True, "executed": False, "exec_id": exec_id,
                    "state": view["state"], "reply_text": reply}

        # Ждём до sec секунд.
        await _wait_terminal(runner, exec_id, sec)
        view, reply = _jobs_status_reply(rec, exec_id, waited_seconds=sec)
        # publish вызываем ДО формирования reply? Нет — reply формируем
        # отдельно, для синхронного ответа dispatchCmd; exec_done собирает
        # свой reply сам, если rec.state терминальный.
        published = _publish_exec_done_if_terminal(rec, adapter)
        ctx.journal.append({"event": "jobs_wait", "exec_id": exec_id,
                            "adapter": adapter, "waited": sec,
                            "state": view["state"],
                            "exec_done_published": published})
        return {"ok": True, "executed": False, "exec_id": exec_id,
                "state": view["state"], "reply_text": reply}

    # ---- type / kill — только для АКТИВНОЙ команды ----
    if not is_current:
        ctx.journal.append({"event": "jobs_reject_not_current", "op": op_l,
                            "exec_id": exec_id, "adapter": adapter,
                            "current": runner.current_id})
        return {"ok": False, "executed": False, "exec_id": exec_id,
                "reply_text": (f"[bridge] ✗ {exec_id} не активен "
                               f"(текущая: {runner.current_id or '—'}); "
                               f"{op_l} применим только к активной команде")}

    if op_l == "type":
        text = (arg or "").rstrip("\n").rstrip("\r")
        if not text:
            return {"ok": False, "executed": False, "exec_id": exec_id,
                    "reply_text": "[bridge] ✗ jobs type: пустой текст"}
        try:
            runner.type_text(text, submit=True)
        except RuntimeError as e:
            return {"ok": False, "executed": False, "exec_id": exec_id,
                    "reply_text": f"[bridge] ✗ {e}"}
        ctx.journal.append({"event": "jobs_type", "exec_id": exec_id,
                            "adapter": adapter, "len": len(text)})
        reply = (f"❯ {op_label} jobs type {exec_id} {text}\n"
                 f"OK · отправлено в сессию: \"{text}\\n\"\n"
                 f"⚙ Статус: {op_label} jobs status {exec_id}")
        return {"ok": True, "executed": False, "exec_id": exec_id,
                "reply_text": reply}

    if op_l == "kill":
        ok = runner.interrupt()
        ctx.journal.append({"event": "jobs_kill", "exec_id": exec_id,
                            "adapter": adapter, "ok": ok})
        if not ok:
            return {"ok": False, "executed": False, "exec_id": exec_id,
                    "reply_text": f"[bridge] ✗ kill не удался (не busy?)"}

        for _ in range(15):   # 15 × 0.2 = 3 с
            if rec.state in TERMINAL_STATES:
                break
            await asyncio.sleep(0.2)

        view, _ = _jobs_status_reply(rec, exec_id, waited_seconds=0)
        tail = _chat_tail(view.get("output_tail") or "(нет вывода)")
        reply = (f"❯ {op_label} jobs kill {exec_id}\n"
                 f"OK · Ctrl+C отправлен (добивание через 2с)\n"
                 f"─ статус после kill: {view['state']} · exit {view['exit_code']}\n"
                 f"─ последние 30 строк:\n{tail}")
        _publish_exec_done_if_terminal(rec, adapter)
        return {"ok": True, "executed": False, "exec_id": exec_id,
                "state": view["state"], "reply_text": reply}

    return {"ok": False, "executed": False, "exec_id": exec_id,
            "reply_text": f"[bridge] ✗ неизвестная jobs-операция: {op_l}"}