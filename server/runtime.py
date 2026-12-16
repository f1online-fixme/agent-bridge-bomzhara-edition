"""Состояние и сервисы agent-bridge."""
from __future__ import annotations

import asyncio
import bisect
import hashlib
import hmac
import json
import os
import re
import tempfile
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
from server.router.targets import TargetRegistry, rewrite
from server.state.journal import Journal
from server.state.runner import TERMINAL_STATES, ExecRunner
from server.state.store import ApprovalStore
from server.terminal.session import TerminalSession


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
        self.exec_done_published = set()
        # exec_id → метаданные чат-исполнения (adapter/source/target/display_cmd):
        # нужно, чтобы запущенная из чата команда дослала финальный exec_done,
        # даже если /api/approve или /ext/exec уже вернули RUNNING по таймауту.
        self.exec_adapters: dict[str, dict] = {}


ctx = RuntimeCtx()
_exec_done_lock = threading.Lock()


class EventBus:
    def __init__(self, capacity: int = 10000):
        self._events: list[tuple[int, dict]] = []
        self._ids: list[int] = []
        self._next_id = 1
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._version = 0
        self._capacity = max(1, int(capacity))

    def publish(self, kind: str, **data) -> int:
        with self._cond:
            eid = self._next_id
            self._next_id += 1
            self._events.append((eid, {"id": eid, "kind": kind, **data, "ts": time.time()}))
            self._ids.append(eid)
            if len(self._events) > self._capacity:
                self._events = self._events[-self._capacity:]
                self._ids = self._ids[-self._capacity:]
            self._version += 1
            self._cond.notify_all()
        return eid

    def since(self, last_id: int) -> list[dict]:
        with self._lock:
            # id монотонны: бинарный поиск вместо сканирования всего буфера
            # на каждый SSE-опрос.
            idx = bisect.bisect_right(self._ids, last_id)
            return [e for _eid, e in self._events[idx:]]

    def wait(self, timeout: float) -> None:
        """Синхронное ожидание нового события (для не-async вызывающих)."""
        with self._cond:
            version = self._version
            self._cond.wait_for(lambda: self._version != version, timeout)

    async def wait_async(self, timeout: float) -> None:
        """Не блокировать event-loop: ожидание уходит в рабочий поток.

        Версия снимается до ожидания, поэтому несколько подписчиков не
        «съедают» пробуждение друг друга (в отличие от общего Event.clear).
        """
        def _wait() -> None:
            with self._cond:
                version = self._version
                self._cond.wait_for(lambda: self._version != version, timeout)

        await asyncio.to_thread(_wait)


class BypassState:
    def __init__(self):
        self.active = False
        self.level = "off"
        self.prod_ok = False
        self.started = 0.0
        self.counter = 0

    def on(self, level: str, prod_ok: bool) -> None:
        self.active = True
        self.level = level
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


def _local_str(ts: float | None) -> str | None:
    if ts is None:
        return None
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


class History:
    """Журнал команд (history.jsonl).

    Для исполненных команд хранит связку с journal.jsonl по ``exec_id`` и
    тайминги: ``started`` (epoch запуска), ``finished`` (epoch завершения),
    ``duration_ms`` и человекочитаемые ``started_at`` / ``finished_at``.
    """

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
        rec = dict(rec)
        now = time.time()
        started = rec.get("started")
        finished = rec.get("finished")
        # ts/date — время запуска команды, если оно известно. Для записей
        # awaiting/rejected/file это время создания записи.
        anchor = started if started is not None else now
        rec["ts"] = anchor
        rec["id"] = f"h_{uuid.uuid4().hex[:12]}"
        rec["date"] = time.strftime("%d.%m.%Y %H:%M", time.localtime(anchor))
        if started is not None and "started_at" not in rec:
            rec["started_at"] = _local_str(started)
        if finished is not None:
            if "finished_at" not in rec:
                rec["finished_at"] = _local_str(finished)
            if started is not None and "duration_ms" not in rec:
                rec["duration_ms"] = max(0, int(round((finished - started) * 1000)))
        with self._lock:
            self._items.append(rec)
            self._items = self._items[-self._cap:]
            self._append_locked(rec)

    def _append_locked(self, rec: dict) -> None:
        try:
            with self._path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def finish_exec(self, rec) -> None:
        """Дописать результат, если команда завершилась уже после
        создания записи (history.add при state=RUNNING)."""
        with self._lock:
            item = None
            for x in reversed(self._items):
                if x.get("exec_id") == rec.id:
                    item = x
                    break
            if item is None:
                return
            item["state"] = rec.state
            if rec.exit_code is not None:
                item["exit_code"] = rec.exit_code
            if rec.finished is not None:
                item["finished"] = rec.finished
                item["finished_at"] = _local_str(rec.finished)
                started = item.get("started")
                if started is not None:
                    item["duration_ms"] = max(
                        0, int(round((rec.finished - started) * 1000)))
            self._rewrite_locked(item.get("id"), rec.id)

    def _rewrite_locked(self, rec_id: str | None, exec_id: str) -> None:
        """Обновить запись в history.jsonl, сохранив все остальные строки.

        В файле может быть больше записей, чем capacity в памяти, поэтому
        читаем его целиком: старый аудит не теряется.
        """
        try:
            raw_lines = self._path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        item = next((x for x in reversed(self._items)
                     if x.get("id") == rec_id), None)
        if item is None:
            return
        out: list[str] = []
        changed = False
        for line in raw_lines:
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                out.append(line)
                continue
            if not changed and obj.get("id") == rec_id and obj.get("exec_id") == exec_id:
                obj.update(item)
                line = json.dumps(obj, ensure_ascii=False)
                changed = True
            out.append(line)
        if not changed:
            return
        tmp = self._path.with_name(self._path.name + ".tmp")
        try:
            tmp.write_text("\n".join(out) + "\n", encoding="utf-8")
            os.replace(tmp, self._path)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def view(self, q: str | None = None, limit: int = 150) -> list[dict]:
        limit = max(0, min(int(limit), 1000))
        with self._lock:
            items = list(reversed(self._items))
        if q:
            ql = q.lower()
            items = [x for x in items if ql in (x.get("raw") or "").lower()]
        return items[:limit]

    def clear_view(self) -> None:
        with self._lock:
            self._items = []


def _resolve_exec_command(item, vault: SecretVault) -> tuple[str, set[str]]:
    """Подставить секреты в команду перед исполнением.

    WinRM кодирует команду в base64 внутри rewrite(), поэтому плейсхолдеры
    нужно раскрыть до кодирования. Для остальных целей достаточно
    подстановки в уже готовую rewritten-строку.
    """
    command, used = vault.resolve(item.rewritten)
    target = getattr(item, "target", None)
    original = getattr(item, "command", None)
    if (target is not None and getattr(target, "type", None) == "winrm"
            and original is not None):
        resolved, used_original = vault.resolve(original)
        rebuilt = rewrite(target, resolved)
        command, used_rebuilt = vault.resolve(rebuilt)
        used = used | used_original | used_rebuilt
    return command, used


class AllQueue:
    def __init__(self):
        self._lock = asyncio.Lock()

    async def run(self, plan, approved: bool, wait_seconds: int) -> list[dict]:
        async with self._lock:
            results = []
            vault: SecretVault = ctx.vault
            runner: ExecRunner = ctx.runner
            for item in plan.items:
                if ctx.paused:
                    results.append({"target": item.target_name,
                                    "error": "paused (kill switch) — /api/resume"})
                    continue
                try:
                    command, used = _resolve_exec_command(item, vault)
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
                # Повторная проверка перед стартом: kill мог прийти, пока
                # резолвились секреты/проверялась занятость терминала.
                if ctx.paused:
                    results.append({"target": item.target_name,
                                    "error": "paused (kill switch) — /api/resume"})
                    continue
                exec_id = runner.start(command, raw=plan.raw, used_aliases=used)
                if ctx.bypass.active:
                    ctx.bypass.tick()
                ctx.journal.append({"event": "route", "exec_id": exec_id,
                                    "raw": plan.raw, "target": item.target_name,
                                    "tier": item.tier, "action": item.action,
                                    "approved": approved})
                rec = await _wait_terminal(runner, exec_id, wait_seconds)
                view = rec_view(rec, vault)
                ctx.stats.record(plan.raw, view["exit_code"])
                ctx.history.add(_history_exec_record(plan.raw, item, view))
                results.append({"target": item.target_name, "state": view["state"],
                                "exit_code": view["exit_code"],
                                "tail": _chat_tail(view["output_tail"])})
            ctx.bus.publish("all_done", results=results)
            return results


class StatsResetRequest(BaseModel):
    pass


class ExecRequest(BaseModel):
    raw: str = Field(min_length=1, max_length=8000)
    wait_seconds: int = Field(default=0, ge=0, le=120)


class TypeRequest(BaseModel):
    text: str = Field(min_length=0, max_length=4000)
    submit: bool = False


class TermResizeRequest(BaseModel):
    """Размер PTY, посчитанный auto-fit в панели (xterm.js)."""
    rows: int = Field(ge=10, le=300)
    cols: int = Field(ge=40, le=1000)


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


_ABS_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
_BAD_PATH_CHARS = set('<>"|?*\x00\r\n')
_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")
# Зарезервированные имена Win32 действуют в любом каталоге и с расширением.
_WIN32_DEVICE_RE = re.compile(
    r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$", re.I)


def _has_win32_device_name(path: str) -> bool:
    for part in re.split(r"[\\/]", path):
        stem = part.rstrip(" .").split(".", 1)[0].rstrip(" .")
        if _WIN32_DEVICE_RE.match(stem):
            return True
    return False


class FileValidationError(Exception):
    pass


def atomic_write_text(dest: Path, text: str) -> None:
    """Запись через временный файл рядом с целью + атомарный replace."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp",
                                    dir=str(dest.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, dest)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _create_file_approval(path: str, content: str, source: str | None = None):
    p = path.strip().strip('"')
    if not p or _BAD_PATH_CHARS.intersection(p):
        raise FileValidationError(f"нужен абсолютный путь без спецсимволов: {p}")
    if p.startswith(("\\\\", "//")):
        raise FileValidationError(f"UNC-пути запрещены: {p}")
    if not _ABS_PATH_RE.match(p):
        raise FileValidationError(f"нужен абсолютный путь: {p}")
    if ":" in p[2:]:
        raise FileValidationError("NTFS alternate data streams запрещены")
    if _SURROGATE_RE.search(p) or _SURROGATE_RE.search(content):
        raise FileValidationError("некорректная Unicode-строка (lone surrogate)")
    if _has_win32_device_name(p):
        raise FileValidationError(f"зарезервированное имя Windows: {p}")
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


def rec_view(r, vault: SecretVault) -> dict:
    mask_out = getattr(vault, "mask_output", vault.mask)
    return {
        "id": r.id, "command": vault.mask(r.command, r.used_aliases), "state": r.state,
        "exit_code": r.exit_code,
        "prompt_hint": mask_out(r.prompt_hint),
        "output_tail": mask_out(r.output_tail),
        "created": r.created, "finished": r.finished,
    }


def _history_exec_record(raw: str, item, view: dict) -> dict:
    """Запись истории с таймингами и связкой exec_id → journal.jsonl."""
    rec = {
        "raw": raw,
        "target": item.target_name,
        "state": view["state"],
        "exit_code": view["exit_code"],
        "tier": item.tier,
        "exec_id": view["id"],
        "started": view.get("created"),
    }
    if view.get("finished") is not None:
        rec["finished"] = view["finished"]
    return rec


def _chat_tail(output_tail: str) -> str:
    out_cfg = ctx.cfg["output"]
    max_chars = out_cfg.get("chat_max_chars", 1500)
    head_chars = out_cfg.get("chat_head_chars", 700)
    
    # v0.5.10: не удаляем отступы первой строки (strip только по \n и trailing пробелам)
    tail = (output_tail or "(нет вывода)").strip("\n\r").rstrip()
    
    if len(tail) > max_chars:
        # При мисконфиге head*2 > max не показываем отрицательное «пропущено».
        head_chars = max(0, min(head_chars, (max_chars - 24) // 2))
        omitted = max(0, len(tail) - 2 * head_chars)
        tail = f"{tail[:head_chars]}\n… [пропущено {omitted} симв.] …\n{tail[-head_chars:]}"
    return tail


def _short_cmd(command: str) -> str:
    limit = ctx.cfg["output"].get("chat_cmd_chars", 80)
    one = " ".join((command or "").split())
    return one if len(one) <= limit else one[:limit].rstrip() + " ..."


def _format_chat_reply(target: str, command: str, exit_code, output_tail: str, ok: bool = True) -> str:
    return f"❯ {_short_cmd(command)}\nexit {exit_code}\n─\n{_chat_tail(output_tail)}"


def _format_terminal_reply(rec, view: dict) -> str:
    display_cmd = rec.raw or rec.command
    return (f"❯ {_short_cmd(display_cmd)}\n"
            f"exit {view['exit_code']}\n"
            f"─\n{_chat_tail(view['output_tail'])}")


def format_pending_reply(command: str, view: dict, exec_id: str,
                         waited_seconds: int) -> str:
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
    bp = ctx.bypass
    if not bp.active:
        return False
    # prod-проверка строго раньше destructive: destructive на prod-цели
    # требует и FULL, и отдельного prod_ok. Иначе FULL без prod_ok
    # исполнял бы rm -rf на prod без карточки и пина.
    if _is_prod_target(item.target_name):
        return bp.level == "full" and bp.prod_ok
    if is_destructive_item(item):
        return bp.level == "full"
    return True


async def execute(raw: str, item, approved: bool, wait_seconds: int = 0,
                  adapter: str | None = None, source: str = "approve",
                  display_cmd: str | None = None):
    from fastapi import HTTPException
    if ctx.paused:
        raise HTTPException(429, "paused (kill switch) — /api/resume")
    vault: SecretVault = ctx.vault
    try:
        command, used = _resolve_exec_command(item, vault)
    except SecretError as e:
        raise HTTPException(422, str(e))
    runner: ExecRunner = ctx.runner
    if runner.busy():
        raise HTTPException(409, f"terminal busy: {runner.current_id}")
    if not ctx.session.is_alive():
        raise HTTPException(503, "shell-сессия мертва — нужен перезапуск сервера")
    # Повторная проверка перед стартом: kill мог прийти, пока резолвились
    # секреты/проверялась занятость терминала.
    if ctx.paused:
        raise HTTPException(429, "paused (kill switch) — /api/resume")
    
    exec_id = runner.start(command, raw=raw, used_aliases=used)
    if adapter:
        ctx.exec_adapters[exec_id] = {
            "adapter": adapter,
            "source": source,
            "target": getattr(item, "target_name", None) or "",
            "display_cmd": display_cmd or raw,
        }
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
    ctx.history.add(_history_exec_record(raw, item, view))
    return view


async def _wait_terminal(runner, exec_id: str, wait_seconds: int):
    deadline = asyncio.get_event_loop().time() + wait_seconds
    while asyncio.get_event_loop().time() < deadline:
        if runner.records[exec_id].state in TERMINAL_STATES:
            break
        await asyncio.sleep(0.2)
    return runner.records[exec_id]


_ext_seen: "OrderedDict[tuple, None]" = OrderedDict()
_ext_lock = threading.Lock()


def ext_dedup(msg_hash: str) -> bool:
    now = time.time()
    with _ext_lock:
        last = _ext_seen.get(msg_hash)
        if last is not None and now - last < 90:
            return True
        _ext_seen[msg_hash] = now
        _ext_seen.move_to_end(msg_hash)
        while len(_ext_seen) > 400:
            _ext_seen.popitem(last=False)
    return False


_JOBS_RE = re.compile(
    r"^(?:@(?P<target>[A-Za-z0-9_]+)\s+)?jobs\s+"
    r"(?P<op>status|wait|type|kill)\s+"
    r"(?P<exec_id>cmd_[a-f0-9]{10})"
    r"(?:\s+(?P<arg>[^\r\n]*))?$",
    re.IGNORECASE,
)


def is_jobs_command(raw: str) -> re.Match | None:
    return _JOBS_RE.match((raw or "").strip())


def _jobs_status_reply(rec, exec_id: str, waited_seconds: int = 0):
    view = rec_view(rec, ctx.vault)
    display_cmd = rec.raw or rec.command
    if rec.state in TERMINAL_STATES:
        reply = _format_terminal_reply(rec, view)
    else:
        reply = format_pending_reply(display_cmd, view, exec_id, waited_seconds)
    return view, reply


def publish_exec_done_event(exec_id: str, *, adapter: str | None,
                            source: str, raw: str, state: str,
                            exit_code: int | None, output_tail: str | None,
                            reply_text: str,
                            target: str | None = None) -> bool:
    """Публикует финальный exec_done ровно один раз на exec_id."""
    adapters = getattr(ctx, "exec_adapters", None)
    if isinstance(adapters, dict):
        adapters.pop(exec_id, None)
    with _exec_done_lock:
        if exec_id in ctx.exec_done_published:
            return False
        ctx.exec_done_published.add(exec_id)
    payload: dict = {
        "source": source,
        "adapter": adapter,
        "exec_id": exec_id,
        "raw": raw,
        "state": state,
        "exit_code": exit_code,
        "output_tail": output_tail,
        "reply_text": reply_text,
    }
    if target is not None:
        payload["target"] = target
    ctx.bus.publish("exec_done", **payload)
    return True


def _publish_exec_done_if_terminal(rec, adapter: str, *,
                                   source: str = "jobs",
                                   target: str | None = None,
                                   display_cmd: str | None = None) -> bool:
    if rec.state not in TERMINAL_STATES:
        return False
    view = rec_view(rec, ctx.vault)
    event_raw = rec.raw or rec.command
    if source in ("approve", "ext"):
        reply_text = _format_chat_reply(
            target or "", display_cmd or event_raw,
            view["exit_code"], view["output_tail"])
    else:
        reply_text = _format_terminal_reply(rec, view)
    return publish_exec_done_event(
        rec.id, adapter=adapter, source=source, raw=event_raw,
        state=view["state"], exit_code=view["exit_code"],
        output_tail=view["output_tail"], reply_text=reply_text,
        target=target if source in ("approve", "ext") else None)


def on_exec_finish(rec) -> None:
    """Watcher runner'а: завершение команды.

    Дописывает историю и, если команда была запущена из чата, пушит
    финальный exec_done. Это покрывает случай, когда /api/approve вернул
    RUNNING по 20-секундному таймауту, а команда (например, WinRM на
    медленном хосте) завершилась позже.
    """
    meta = None
    adapters = getattr(ctx, "exec_adapters", None)
    if isinstance(adapters, dict):
        meta = adapters.pop(rec.id, None)
    try:
        # INTERRUPTED (kill-switch) доставляет отдельное событие killed;
        # не перетираем его финальным ответом команды.
        if meta and meta.get("adapter") and rec.state != "INTERRUPTED":
            _publish_exec_done_if_terminal(
                rec, meta["adapter"],
                source=meta.get("source") or "approve",
                target=meta.get("target"),
                display_cmd=meta.get("display_cmd"))
    finally:
        history = getattr(ctx, "history", None)
        if history is not None:
            history.finish_exec(rec)


async def handle_jobs(op: str, exec_id: str, arg: str,
                      adapter: str, target: str | None = None) -> dict:
    runner: ExecRunner = ctx.runner
    if target and target.lower() != "local":
        ctx.journal.append({"event": "jobs_reject_foreign_target", "op": op,
                            "exec_id": exec_id, "adapter": adapter,
                            "target": target})
        return {"ok": False, "executed": False,
                "reply_text": (f"[bridge] ✗ jobs выполняется только на @local "
                               f"(получено @{target})")}
    rec = runner.records.get(exec_id)
    if not rec:
        ctx.journal.append({"event": "jobs_miss", "op": op,
                            "exec_id": exec_id, "adapter": adapter})
        return {"ok": False, "executed": False,
                "reply_text": f"[bridge] ✗ неизвестный exec_id: {exec_id}"}

    is_current = (runner.current_id == exec_id)
    op_l = op.lower()
    op_label = "@local"

    if op_l == "status":
        view, reply = _jobs_status_reply(rec, exec_id, waited_seconds=0)
        _publish_exec_done_if_terminal(rec, adapter)
        ctx.journal.append({"event": "jobs_status", "exec_id": exec_id,
                            "adapter": adapter, "state": view["state"]})
        return {"ok": True, "executed": False, "exec_id": exec_id,
                "state": view["state"], "reply_text": reply}

    if op_l == "wait":
        try:
            sec = int((arg or "").strip() or "60")
        except ValueError:
            sec = 60
        sec = max(1, min(sec, 60))

        if rec.state in TERMINAL_STATES:
            view, reply = _jobs_status_reply(rec, exec_id, waited_seconds=0)
            published = _publish_exec_done_if_terminal(rec, adapter)
            ctx.journal.append({"event": "jobs_wait_terminal_already",
                                "exec_id": exec_id, "adapter": adapter,
                                "state": view["state"],
                                "exec_done_published": published})
            return {"ok": True, "executed": False, "exec_id": exec_id,
                    "state": view["state"], "reply_text": reply}

        await _wait_terminal(runner, exec_id, sec)
        view, reply = _jobs_status_reply(rec, exec_id, waited_seconds=sec)
        published = _publish_exec_done_if_terminal(rec, adapter)
        ctx.journal.append({"event": "jobs_wait", "exec_id": exec_id,
                            "adapter": adapter, "waited": sec,
                            "state": view["state"],
                            "exec_done_published": published})
        return {"ok": True, "executed": False, "exec_id": exec_id,
                "state": view["state"], "reply_text": reply}

    if not is_current:
        ctx.journal.append({"event": "jobs_reject_not_current", "op": op_l,
                            "exec_id": exec_id, "adapter": adapter,
                            "current": runner.current_id})
        return {"ok": False, "executed": False, "exec_id": exec_id,
                "reply_text": (f"[bridge] ✗ {exec_id} не активен "
                               f"(текущая: {runner.current_id or '—'}); "
                               f"{op_l} применим только к активной команде")}

    if op_l == "type":
        if rec.state != "NEEDS_INPUT":
            ctx.journal.append({"event": "jobs_type_reject_state",
                                "exec_id": exec_id, "adapter": adapter,
                                "state": rec.state})
            return {"ok": False, "executed": False, "exec_id": exec_id,
                    "reply_text": (f"[bridge] ✗ jobs type: команда не ждёт ввода "
                                   f"(state={rec.state}); доступно только в NEEDS_INPUT")}
        raw_text = arg or ""
        if "\n" in raw_text or "\r" in raw_text:
            return {"ok": False, "executed": False, "exec_id": exec_id,
                    "reply_text": "[bridge] ✗ jobs type: перевод строки запрещён — "
                                  "интерактивный ответ должен быть одной строкой"}
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_text):
            return {"ok": False, "executed": False, "exec_id": exec_id,
                    "reply_text": "[bridge] ✗ jobs type: control-символы запрещены"}
        text = raw_text.rstrip("\n\r")
        if not text:
            return {"ok": False, "executed": False, "exec_id": exec_id,
                    "reply_text": "[bridge] ✗ jobs type: пустой текст"}
        try:
            type_current = getattr(runner, "type_current", None)
            if callable(type_current):
                sent = type_current(exec_id, text, submit=True)
                if not sent:
                    ctx.journal.append({"event": "jobs_type_reject_race",
                                        "exec_id": exec_id, "adapter": adapter,
                                        "state": rec.state})
                    return {"ok": False, "executed": False, "exec_id": exec_id,
                            "reply_text": (f"[bridge] ✗ jobs type: команда уже "
                                           f"завершилась или не ждёт ввода "
                                           f"(state={rec.state})")}
            else:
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

        for _ in range(15):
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