from __future__ import annotations

import asyncio
import hmac
import json
import threading
import os
import secrets
import shutil
import subprocess
import time
import hashlib
import re
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from server.config import load_config, load_yaml, resolve_token
from server.router.pipeline import Pipeline
from server.router.policy import PolicyEngine, SessionStats
from server.router.secrets import SecretError, SecretVault
from server.router.targets import TargetRegistry, parse_raw
from server.state.journal import Journal
from server.state.runner import TERMINAL_STATES, ExecRunner
from server.state.store import ApprovalStore
from server.terminal.session import TerminalSession

ROOT = Path(__file__).resolve().parent.parent


def _probe(path: Path) -> bool:
    try:
        r = subprocess.run(
            [str(path), "-NoProfile", "-Command", "$PSVersionTable.PSVersion.ToString()"],
            capture_output=True, timeout=20, text=True, encoding="utf-8", errors="replace",
        )
        ok = r.returncode == 0 and bool(r.stdout.strip())
        print(f"[bridge] probe {path} → {'OK ' + r.stdout.strip() if ok else 'FAIL'}")
        return ok
    except (OSError, subprocess.TimeoutExpired) as e:
        print(f"[bridge] probe {path} → FAIL: {e}")
        return False


def resolve_shell(shell: str) -> str:
    if shell != "auto":
        p = Path(shell)
        if p.is_file():
            return str(p)
        w = shutil.which(shell)
        if w:
            return w
        raise RuntimeError(f"shell не найден: {shell}")
    candidates = [
        Path(r"C:\Program Files\PowerShell\7\pwsh.exe"),
        Path(os.environ.get("LOCALAPPDATA", "")) / r"Microsoft\WindowsApps\pwsh.exe",
    ]
    w = shutil.which("pwsh")
    if w and "program files\\windowsapps" not in w.lower():
        candidates.append(Path(w))
    candidates.append(Path(r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"))
    for c in candidates:
        if c.is_file() and _probe(c):
            return str(c)
    raise RuntimeError("не найден ни один исполняемый shell (pwsh/powershell)")


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = load_config()
    app.state.cfg = cfg
    app.state.journal = Journal(Path(cfg["paths"]["log_dir"]))
    app.state.paused = False

    shell_path = resolve_shell(cfg["terminal"]["shell"])
    print(f"[bridge] shell: {shell_path}")
    init_ps1 = Path(__file__).parent / "terminal" / "init.ps1"
    init_line = f". '{init_ps1}'"

    session = TerminalSession(shell_path, cwd=cfg["terminal"]["cwd"],
                              cols=cfg["terminal"]["cols"], rows=cfg["terminal"]["rows"])
    if session.wait_ready(init_line, timeout=cfg["terminal"]["ready_timeout"]):
        print("[bridge] shell готов (init.ps1 отработал)")
    else:
        print("[bridge] ВНИМАНИЕ: __BRIDGE_READY__ не получен.")
        tail = session.capture.since(max(0, len(session.capture) - 600))
        print(f"[bridge] хвост потока: {tail!r}")
    app.state.session = session

    vault = SecretVault(ROOT / "config" / "secrets.yaml")
    policies = load_yaml(ROOT / "config" / "policies.yaml")
    policy = PolicyEngine(policies)
    registry = TargetRegistry(ROOT / "config" / "hosts.yaml")
    app.state.pipeline = Pipeline(registry, policy, vault)
    app.state.stats = SessionStats()
    app.state.registry = registry
    app.state.vault = vault
    app.state.approvals = ApprovalStore(mask_fn=vault.mask)

    try:
        n_targets = len(registry.resolve("all")) + 1
    except Exception:
        n_targets = 1
    print(f"[bridge] роутинг: целей={n_targets}, секретов={len(vault._values)}")

    app.state.runner = ExecRunner(session, cfg, app.state.journal, mask_fn=vault.mask)

    cfg["auth"]["token"] = resolve_token(cfg)

    # PID-файл для watchdog
    pid_path = Path(cfg["paths"]["log_dir"]) / "bridge.pid"
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text(str(os.getpid()))
    print(f"[bridge] PID: {os.getpid()} → {pid_path}")

    print(f"[bridge] готов: http://{cfg['server']['host']}:{cfg['server']['port']}")
    yield
    session.close()

    # cleanup PID-файла при штатном закрытии
    pid_path = Path(cfg["paths"]["log_dir"]) / "bridge.pid"
    if pid_path.exists():
        pid_path.unlink()
        print("[bridge] PID-файл удалён")


app = FastAPI(title="agent-bridge", version="0.4.0", lifespan=lifespan)


def require_token(request: Request) -> None:
    cfg = request.app.state.cfg
    hdr = request.headers.get(cfg["auth"]["header"], "")
    if not hmac.compare_digest(str(hdr), str(cfg["auth"]["token"])):
        raise HTTPException(403, "bad token")


app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://chat.z.ai", "https://www.chat.z.ai"],
    allow_methods=["GET"],
    allow_headers=["X-Bridge-Token"],
)


# ---------- push-шина (этап 5.1) ----------
class EventBus:
    """Outbox событий для подписчиков (SSE-legacy + SW-поллинг events_since)."""
    def __init__(self, capacity: int = 2000):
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


app.state.bus = EventBus()
app.state.adapters: dict[str, dict] = {}


class StatsResetRequest(BaseModel):
    pass


@app.post("/api/stats/reset")
def api_stats_reset(_: None = Depends(require_token)):
    app.state.stats.reset()
    return {"reset": True}
    
    
# ---------- BYPASS (этап B1) ----------
class BypassState:
    """Режим BYPASS: команды без подтверждений.
    soft — всё авто, отчёты ждут Enter оператора (destructive/prod — карточка без пина).
    full — полная автономия: авто-отправка отчётов в чат.
    counter — только для отображения оператору. НИЧЕГО не останавливает."""
    def __init__(self):
        self.active = False
        self.level = "off"          # off | soft | full
        self.prod_ok = False
        self.started = 0.0
        self.counter = 0

    def on(self, level: str, prod_ok: bool) -> None:
        self.active = True
        self.level = level
        self.prod_ok = prod_ok
        self.started = time.time()
        self.counter = 0

    def off(self) -> None:
        self.active = False
        self.level = "off"
        self.prod_ok = False
        self.counter = 0

    def tick(self) -> None:
        self.counter += 1


app.state.bypass = BypassState()


class History:
    """История команд для панели: append-only JSONL + in-memory хвост,
    загружаемый при старте (переживает перезапуски сервера)."""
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


app.state.history = History(Path(load_config()["paths"]["log_dir"]), capacity=500)


class HeartbeatRequest(BaseModel):
    adapter: str = Field(min_length=1, max_length=32)
    selectors_ok: bool
    url: str = Field(default="", max_length=500)


@app.post("/ext/heartbeat")
def ext_heartbeat(req: HeartbeatRequest, _: None = Depends(require_token)):
    app.state.adapters[req.adapter] = {
        "selectors_ok": req.selectors_ok, "url": req.url, "ts": time.time()}
    return {"ok": True}


@app.get("/ext/events")
async def ext_events(request: Request, since: int = 0, _: None = Depends(require_token)):
    """SSE-канал событий (legacy: основной канал — SW-поллинг events_since)."""
    ROTATE_SEC = 25.0

    async def gen():
        pos = max(0, since)
        deadline = time.monotonic() + ROTATE_SEC
        while True:
            if await request.is_disconnected():
                return
            for e in app.state.bus.since(pos):
                pos = e["id"]
                yield f"id: {pos}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n"
            if time.monotonic() > deadline:
                return
            if not app.state.bus.since(pos):
                app.state.bus.wait(0.3)
            await asyncio.sleep(0.05)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})


@app.get("/ext/events_since/{since}")
def ext_events_since(since: int, _: None = Depends(require_token)):
    return {"events": app.state.bus.since(max(0, since))}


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

_ABS_PATH_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")
_BAD_PATH_CHARS = set('<>"|?*\x00')


class _FileValidationError(Exception):
    pass


def _create_file_approval(path: str, content: str, source: str | None = None):
    """Общая валидация пути + создание карточки подтверждения для доставки
    файла — /api/file и /ext/file делали это дословно одинаково, с риском
    разойтись при правке одного места без другого (например, при ужесточении
    _ABS_PATH_RE/_BAD_PATH_CHARS)."""
    p = path.strip().strip('"')
    if _BAD_PATH_CHARS.intersection(p) or not _ABS_PATH_RE.match(p):
        raise _FileValidationError(f"нужен абсолютный путь без спецсимволов: {p}")
    if Path(p).is_dir():
        raise _FileValidationError(f"путь указывает на существующий каталог: {p}")
    existed = Path(p).exists()
    sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
    bp = app.state.bypass
    bypass_soft = bp.active and bp.level == "soft"
    ap = app.state.approvals.add(
        raw=f"@file {p}", item=None, kind="file",
        rewritten_masked=(f"{p}\n{len(content)} символов · sha256 {sha[:12]}…\n"
                          + ("ПЕРЕЗАПИСЬ — бэкап будет создан" if existed else "новый файл")),
        bypass_soft=bypass_soft,
    )
    ap.content = content
    ap.meta = {"path": p, "existed": existed, "sha256": sha}
    app.state.history.add({"raw": f"@file {p}", "target": "local",
                           "state": "awaiting", "action": "confirm_id",
                           "tier": "file"})
    journal_event = {"event": "approval_created", "approval_id": ap.id,
                     "kind": "file", "raw": f"@file {p}", "target": "local",
                     "tier": "write", "action": "confirm_id"}
    if source:
        journal_event["source"] = source
    app.state.journal.append(journal_event)
    return ap


def rec_view(r, vault: SecretVault) -> dict:
    return {
        "id": r.id, "command": vault.mask(r.command), "state": r.state,
        "exit_code": r.exit_code, "prompt_hint": r.prompt_hint,
        "output_tail": r.output_tail,
        "created": r.created, "finished": r.finished,
    }

    
def _chat_tail(output_tail: str) -> str:
    """Единая обрезка вывода для показа в composer чата — голова+хвост с
    индикацией объёма пропущенного. Общая для одиночного exec (auto/bypass,
    approve) и для КАЖДОЙ цели в @all — раньше у @all была отдельная грубая
    обрезка tail[:400] без хвоста вообще, и результат к тому же не
    отображался в чате."""
    out_cfg = app.state.cfg["output"]
    max_chars = out_cfg.get("chat_max_chars", 1500)
    head_chars = out_cfg.get("chat_head_chars", 700)
    tail = (output_tail or "(нет вывода)").strip()
    if len(tail) > max_chars:
        omitted = len(tail) - 2 * head_chars
        tail = f"{tail[:head_chars]}\n… [пропущено {omitted} симв.] …\n{tail[-head_chars:]}"
    return tail


def _short_cmd(command: str) -> str:
    """Команда в ответе чата — одной строкой-отрывком: полный текст модель
    только что сама написала, а в композере он тратит токены впустую."""
    limit = app.state.cfg["output"].get("chat_cmd_chars", 80)
    one = " ".join((command or "").split())
    return one if len(one) <= limit else one[:limit].rstrip() + " ..."


def _format_chat_reply(target: str, command: str, exit_code, output_tail: str, ok: bool = True) -> str:
    """Единое форматирование ответа в composer чата — auto/bypass-исполнение
    и exec_done после одобрения карточки. Модели нужен только результат:
    без метки [bridge], без цели и без знака успеха (о нём говорит exit N).
    target и ok оставлены в сигнатуре, чтобы не трогать места вызова."""
    return f"❯ {_short_cmd(command)}\nexit {exit_code}\n─\n{_chat_tail(output_tail)}"


def _raw_of(req: ExecRequest) -> str:
    raw = req.raw.strip()
    if not raw:
        raise HTTPException(422, "пустая команда")
    return raw


def _plan_or_422(app, raw: str):
    plan = app.state.pipeline.plan(raw)
    if plan.issues:
        raise HTTPException(422, detail={
            "issues": [{"code": i.code, "message": i.message} for i in plan.issues]})
    return plan


def _lookup_target(name: str):
    reg = getattr(app.state, "registry", None)
    return reg.lookup(name) if reg else None


def _is_prod_target(name: str) -> bool:
    t = _lookup_target(name)
    return bool(t and "prod" in (t.tags or ()))


def _is_destructive_item(item) -> bool:
    return item.tier == "destructive"


def _bypass_allows(item) -> bool:
    """Политика BYPASS: что исполняется без подтверждений.
    soft: всё, кроме destructive и prod-целей.
    full: всё; prod — только с prod_ok."""
    bp = app.state.bypass
    if not bp.active:
        return False
    if _is_destructive_item(item):
        return bp.level == "full"
    if _is_prod_target(item.target_name):
        return bp.level == "full" and bp.prod_ok
    return True


async def _execute(app, raw: str, item, approved: bool, wait_seconds: int = 0):
    """Путь исполнения: resolve секретов → старт → журнал → ожидание."""
    vault: SecretVault = app.state.vault
    try:
        command = vault.resolve(item.rewritten)
    except SecretError as e:
        raise HTTPException(422, str(e))
    runner: ExecRunner = app.state.runner
    if runner.busy():
        raise HTTPException(409, f"terminal busy: {runner.current_id}")
    if not app.state.session.is_alive():
        raise HTTPException(503, "shell-сессия мертва — нужен перезапуск сервера")
    exec_id = runner.start(command)
    if app.state.bypass.active:
        app.state.bypass.tick()
    app.state.journal.append({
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
    app.state.stats.record(raw, view["exit_code"])
    app.state.history.add({"raw": raw, "target": item.target_name,
                           "state": view["state"], "exit_code": view["exit_code"],
                           "tier": item.tier})
    return view


@app.get("/api/health")
def health(_: None = Depends(require_token)):
    s: TerminalSession = app.state.session
    r: ExecRunner = app.state.runner
    return {"pid": os.getpid(),
            "shell_alive": s.is_alive(), "ready": s.ready.is_set(),
            "busy": r.busy(), "current": r.current_id, "paused": app.state.paused,
            "events_len": app.state.bus._next_id - 1}


@app.get("/api/state")
def api_state(_: None = Depends(require_token)):
    s: TerminalSession = app.state.session
    r: ExecRunner = app.state.runner
    bp = app.state.bypass
    return {
        "health": {"shell_alive": s.is_alive(), "ready": s.ready.is_set(),
                   "busy": r.busy(), "current": r.current_id},
        "paused": app.state.paused,
        "bypass": {"active": bp.active, "level": bp.level,
                   "prod_ok": bp.prod_ok, "counter": bp.counter},
        "term": {"cols": app.state.cfg["terminal"]["cols"],
                 "rows": app.state.cfg["terminal"]["rows"],
                 "stream_len": len(app.state.session.raw)},
        "stats": app.state.stats.view(),                 
        "pending": app.state.approvals.view(),
        "adapters": app.state.adapters,
        "recent": [rec_view(x, app.state.vault)
                   for x in list(r.records.values())[-15:][::-1]],
    }


@app.post("/api/plan")
def api_plan(req: ExecRequest, _: None = Depends(require_token)):
    plan = app.state.pipeline.plan(_raw_of(req))
    return {
        "raw": plan.raw, "selector": plan.selector,
        "items": [{"target": i.target_name, "rewritten": i.rewritten,
                   "tier": i.tier, "action": i.action, "rule": i.rule}
                  for i in plan.items],
        "issues": [{"code": i.code, "message": i.message} for i in plan.issues],
    }


@app.post("/api/exec")
async def api_exec(req: ExecRequest, _: None = Depends(require_token)):
    """auto → исполнение; confirm/confirm_id → карточка; @all → карточка серии.
    BYPASS: все тир-барьеры снимаются (destructive/prod — по уровню).
    soft: destructive/prod всё ещё дают карточку, но без пина."""
    if app.state.paused:
        raise HTTPException(429, "paused (kill switch) — /api/resume")
    raw = _raw_of(req)
    plan = _plan_or_422(app, raw)

    bp = app.state.bypass
    bypass_soft = bp.active and bp.level == "soft"

    if len(plan.items) != 1:
        if not plan.selector.startswith("all"):
            raise HTTPException(422, "multi-target без @all-селектора не поддерживается")
        ap = app.state.approvals.add(raw, item=None, kind="all",
                                     rewritten_masked=f"{len(plan.items)} целей: " +
                                     ", ".join("@" + i.target_name for i in plan.items),
                                     bypass_soft=bypass_soft)
        ap.meta["plan"] = plan
        app.state.history.add({"raw": raw, "target": ", ".join("@" + i.target_name for i in plan.items),
                               "state": "awaiting", "action": "series",
                               "tier": "multi"})
        app.state.journal.append({"event": "approval_created", "approval_id": ap.id,
                                  "raw": raw, "kind": "all",
                                  "targets": [i.target_name for i in plan.items],
                                  "source": "panel"})
        return {"status": "awaiting_approval", "approval_id": ap.id, "code": ap.code,
                "targets": [i.target_name for i in plan.items]}

    item = plan.items[0]

    if item.action != "auto" and not _bypass_allows(item):
        ap = app.state.approvals.add(raw, item, bypass_soft=bypass_soft)
        app.state.history.add({"raw": raw, "target": item.target_name,
                               "state": "awaiting", "action": item.action,
                               "tier": item.tier})
        app.state.journal.append({
            "event": "approval_created", "approval_id": ap.id, "raw": raw,
            "target": item.target_name, "tier": item.tier, "action": item.action})
        return {"status": "awaiting_approval", "approval_id": ap.id,
                "code": ap.code, "target": item.target_name,
                "tier": ap.tier, "action": ap.action, "rewritten": ap.rewritten_masked}
    return await _execute(app, raw, item, approved=True, wait_seconds=req.wait_seconds)


class AllQueue:
    """Последовательное исполнение @all-планов. Один активный прогон."""
    def __init__(self):
        self._lock = asyncio.Lock()

    async def run(self, plan, approved: bool, wait_seconds: int) -> list[dict]:
        async with self._lock:
            results = []
            vault: SecretVault = app.state.vault
            runner: ExecRunner = app.state.runner
            for item in plan.items:
                try:
                    command = vault.resolve(item.rewritten)
                except SecretError as e:
                    results.append({"target": item.target_name, "error": str(e)})
                    continue
                if runner.busy():
                    results.append({"target": item.target_name, "error": "terminal busy"})
                    break
                if not app.state.session.is_alive():
                    results.append({"target": item.target_name,
                                    "error": "shell-сессия мертва — нужен перезапуск сервера"})
                    break
                exec_id = runner.start(command)
                if app.state.bypass.active:
                    app.state.bypass.tick()
                app.state.journal.append({"event": "route", "exec_id": exec_id,
                                          "raw": plan.raw, "target": item.target_name,
                                          "tier": item.tier, "action": item.action,
                                          "approved": approved})
                rec = await _wait_terminal(runner, exec_id, wait_seconds)
                view = rec_view(rec, vault)
                app.state.stats.record(plan.raw, view["exit_code"])
                app.state.history.add({"raw": plan.raw, "target": item.target_name,
                                       "state": view["state"], "exit_code": view["exit_code"],
                                       "tier": item.tier})
                results.append({"target": item.target_name, "state": view["state"],
                                "exit_code": view["exit_code"],
                                "tail": _chat_tail(view["output_tail"])})
            app.state.bus.publish("all_done", results=results)
            return results


app.state.all_queue = AllQueue()


@app.post("/api/approve")
async def api_approve(req: ApproveRequest, _: None = Depends(require_token)):
    """Пин-подтверждение. Идемпотентно: повторный вызов не теряет и не дублирует.
    bypass_soft: карточка создана при активном soft-режиме — пин не требуется,
    единственный барьер кнопка «Выполнить»."""
    if app.state.paused:
        raise HTTPException(429, "paused (kill switch) — /api/resume")
    ap = app.state.approvals.pop(req.id)     # атомарный захват карточки
    if not ap:
        app.state.journal.append({"event": "approve_miss", "approval_id": req.id})
        return {"status": "already_done", "approval_id": req.id}
    if ap.action == "confirm_id" and not ap.bypass_soft:
        typed = (req.typed or "").strip().lower()
        if not typed or not hmac.compare_digest(typed, ap.code):
            app.state.approvals.add_back(ap)   # вернуть — пин неверный, карточку не теряем
            raise HTTPException(403, f"введите пин карточки ({ap.code})")
    # --- файловая доставка ---
    if ap.kind == "file":
        # файл = данные: НЕ резолвим секреты в контенте (защита от
        # случайных {{...}} в документах/коде), пишем как есть
        resolved = ap.content or ""
        dest = Path(ap.meta["path"])
        backup = None
        if ap.meta.get("existed") and dest.exists():
            bdir = Path(app.state.cfg["paths"]["log_dir"]) / "backups"
            bdir.mkdir(parents=True, exist_ok=True)
            backup = bdir / f"{time.strftime('%Y%m%d_%H%M%S')}_{dest.name}"
            shutil.copy2(dest, backup)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(resolved, encoding="utf-8", newline="")
        res = {"written": str(dest), "backup": str(backup) if backup else None,
               "bytes": len(resolved.encode("utf-8"))}
        app.state.bus.publish("file_done", path=str(dest), backup=res["backup"],
                              bytes=res["bytes"], sha256=ap.meta.get("sha256"))
        app.state.history.add({"raw": f"@file {ap.meta['path']}", "target": "local",
                               "state": "written", "exit_code": 0,
                               "tier": "file"})
        app.state.journal.append({"event": "file_written", "approval_id": ap.id,
                                  "path": str(dest), "backup": res["backup"],
                                  "bytes": res["bytes"]})
        return res

    # --- @all-очередь ---
    if ap.kind == "all":
        plan = ap.meta.get("plan")
        app.state.journal.append({"event": "approval_approved", "approval_id": ap.id,
                                  "raw": ap.raw, "kind": "all",
                                  "bypass_soft": ap.bypass_soft})
        results = await app.state.all_queue.run(plan, approved=True,
                                                wait_seconds=req.wait_seconds or 60)
        return {"status": "all_done", "results": results}

    # --- обычная команда: не терять при busy ---
    runner: ExecRunner = app.state.runner
    if runner.busy():
        app.state.approvals.add_back(ap)
        app.state.journal.append({"event": "approve_busy", "approval_id": ap.id, "raw": ap.raw})
        raise HTTPException(409, f"terminal busy: {runner.current_id} — карточка возвращена в очередь, повтори позже")
    if not app.state.session.is_alive():
        app.state.approvals.add_back(ap)
        raise HTTPException(503, "shell-сессия мертва — нужен перезапуск сервера")

    app.state.journal.append({"event": "approval_approved", "approval_id": ap.id,
                              "raw": ap.raw, "edited": ap.edited,
                              "bypass_soft": ap.bypass_soft})
    res = await _execute(app, ap.raw, ap.item, approved=True, wait_seconds=req.wait_seconds)
    _, clean_cmd = parse_raw(ap.raw)
    reply_text = _format_chat_reply(ap.item.target_name, clean_cmd,
                                    res["exit_code"], res["output_tail"])
    app.state.bus.publish("exec_done", source="approve",
                          adapter=ap.meta.get("adapter"), exec_id=res["id"],
                          raw=ap.raw, target=ap.item.target_name,
                          state=res["state"], exit_code=res["exit_code"],
                          output_tail=res["output_tail"], reply_text=reply_text)
    return res


@app.post("/api/reject")
def api_reject(req: RejectRequest, _: None = Depends(require_token)):
    ap = app.state.approvals.pop(req.id)
    if not ap:
        raise HTTPException(404, "unknown approval")
    app.state.history.add({"raw": ap.raw,
                           "target": ap.item.target_name if ap.item else "local",
                           "state": "rejected",
                           "tier": ap.item.tier if ap.item else "unknown"})
    app.state.bus.publish("rejected", approval_id=ap.id, raw=ap.raw,
                          adapter=ap.meta.get("adapter"))
    app.state.journal.append({"event": "approval_rejected", "approval_id": ap.id, "raw": ap.raw})
    return {"rejected": ap.id}


@app.post("/api/edit")
async def api_edit(req: EditRequest, _: None = Depends(require_token)):
    ap = app.state.approvals.get(req.id)
    if not ap:
        raise HTTPException(404, "unknown approval")
    plan = _plan_or_422(app, req.raw.strip())
    if len(plan.items) != 1:
        raise HTTPException(422, "multi-target не поддерживается в одной карточке")
    item = plan.items[0]
    if item.action == "auto":
        app.state.approvals.pop(req.id)
        app.state.journal.append({"event": "approval_edited", "approval_id": ap.id,
                                  "raw_old": ap.raw, "raw_new": req.raw, "became_auto": True})
        return await _execute(app, req.raw.strip(), item, approved=True, wait_seconds=15)
    updated = app.state.approvals.update(req.id, req.raw.strip(), item)
    app.state.journal.append({"event": "approval_edited", "approval_id": ap.id,
                              "raw_old": ap.raw, "raw_new": req.raw})
    return {"edited": updated.id, "action": updated.action, "rewritten": updated.rewritten_masked}


@app.post("/api/kill")
def api_kill(_: None = Depends(require_token)):
    interrupted = app.state.runner.interrupt()
    cleared = app.state.approvals.clear()
    app.state.paused = True
    app.state.bypass.off()
    app.state.journal.append({"event": "kill", "interrupted": interrupted,
                              "cleared": cleared, "bypass": "off"})
    app.state.bus.publish("killed", interrupted=interrupted, cleared=cleared)
    return {"paused": True, "interrupted": interrupted, "cleared": cleared}


@app.post("/api/resume")
def api_resume(_: None = Depends(require_token)):
    app.state.paused = False
    app.state.journal.append({"event": "resume"})
    return {"paused": False}


class BypassRequest(BaseModel):
    level: str = Field(pattern="^(soft|full)$")
    prod_ok: bool = False


@app.post("/api/bypass/on")
def api_bypass_on(req: BypassRequest, _: None = Depends(require_token)):
    bp = app.state.bypass
    bp.on(req.level, req.prod_ok)
    app.state.journal.append({"event": "bypass_on", "level": req.level,
                              "prod_ok": req.prod_ok})
    app.state.bus.publish("bypass_on", level=req.level, prod_ok=req.prod_ok)
    return {"bypass": "on", "level": req.level, "prod_ok": req.prod_ok}


@app.post("/api/bypass/off")
def api_bypass_off(_: None = Depends(require_token)):
    bp = app.state.bypass
    was = bp.active
    bp.off()
    app.state.journal.append({"event": "bypass_off"})
    if was:
        app.state.bus.publish("bypass_off")
    return {"bypass": "off"}


@app.get("/api/term")
async def api_term(request: Request, since: int = -1, _: None = Depends(require_token)):
    """SSE сырого VT-потока. since=-1 → хвост 4КБ; далее Last-Event-ID → delta."""
    ROTATE_SEC = 25.0

    async def gen():
        raw = app.state.session.raw
        last_id = request.headers.get("last-event-id")
        if last_id is not None:
            try:
                pos = int(last_id)
            except ValueError:
                pos = max(0, len(raw) - 4096)
        else:
            pos = max(0, len(raw) - 4096) if since < 0 else max(since, 0)

        if since < 0 and last_id is None:
            txt, end = raw.since_pair(pos)
            nl = txt.find("\n")
            if nl > 0:
                pos += nl + 1

        deadline = time.monotonic() + ROTATE_SEC
        last_beat = time.monotonic()
        while True:
            if await request.is_disconnected():
                return
            chunk, end = raw.since_pair(pos)
            if end > pos:
                pos = end
                last_beat = time.monotonic()
                yield f"id: {pos}\ndata: {json.dumps({'d': chunk})}\n\n"
            elif time.monotonic() - last_beat > 15:
                yield ": ping\n\n"
                last_beat = time.monotonic()
            if time.monotonic() > deadline:
                return
            await asyncio.sleep(0.08)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})


@app.get("/api/exec/{exec_id}")
def api_exec_get(exec_id: str, _: None = Depends(require_token)):
    rec = app.state.runner.records.get(exec_id)
    if not rec:
        raise HTTPException(404, "unknown exec_id")
    return rec_view(rec, app.state.vault)


@app.get("/api/execs")
def api_execs(_: None = Depends(require_token)):
    return [rec_view(r, app.state.vault) for r in app.state.runner.records.values()]


@app.post("/api/type")
def api_type(req: TypeRequest, _: None = Depends(require_token)):
    if req.text:
        try:
            app.state.runner.type_text(req.text, req.submit)
        except RuntimeError as e:
            raise HTTPException(503, str(e))
    return {"ok": True}


@app.post("/api/interrupt")
def api_interrupt(_: None = Depends(require_token)):
    return {"interrupted": app.state.runner.interrupt()}


@app.get("/api/screen")
def api_screen(lines: int = 30, _: None = Depends(require_token)):
    return {"lines": app.state.session.tail_lines(min(max(lines, 1), 200))}


@app.post("/api/file")
def api_file(req: FileRequest, _: None = Depends(require_token)):
    """Курьерская доставка файла (MVP: только local). Всегда confirm_id."""
    if app.state.paused:
        raise HTTPException(429, "paused (kill switch) — /api/resume")
    if req.target != "local":
        raise HTTPException(422, "доставка на ssh-цели — этап 4")
    try:
        ap = _create_file_approval(req.path, req.content)
    except _FileValidationError as e:
        raise HTTPException(422, str(e))
    return {"status": "awaiting_approval", "approval_id": ap.id, "code": ap.code,
            "path": ap.meta["path"], "existed": ap.meta["existed"]}


@app.get("/api/history")
def api_history(q: str = "", limit: int = 150, _: None = Depends(require_token)):
    return {"items": app.state.history.view(q or None, limit)}


@app.post("/api/history/clear")
def api_history_clear(_: None = Depends(require_token)):
    app.state.history.clear_view()
    return {"cleared": True}


class ExtCommandRequest(BaseModel):
    raw: str = Field(min_length=1, max_length=8000)
    msg_hash: str = Field(min_length=1, max_length=64)
    url: str = Field(default="", max_length=500)
    adapter: str = Field(default="zai", max_length=32)


_ext_seen: "OrderedDict[tuple, None]" = OrderedDict()   # дедуп: (msg_hash, окно 90с)
_ext_lock = threading.Lock()


def _ext_dedup(msg_hash: str) -> bool:
    key = (msg_hash, int(time.time() // 90))
    with _ext_lock:
        if key in _ext_seen:
            return True
        _ext_seen[key] = None
        while len(_ext_seen) > 400:
            _ext_seen.popitem(last=False)
    return False
    

@app.post("/ext/command")
def ext_command(req: ExtCommandRequest, request: Request, _: None = Depends(require_token)):
    """MVP read-only: команда из чата → план в ЖУРНАЛ. Не исполняется никогда."""
    origin = request.headers.get("origin", "")
    if not origin.startswith("chrome-extension://"):
        raise HTTPException(403, f"bad origin: {origin or 'none'}")

    if _ext_dedup(req.msg_hash):
        return {"ok": True, "duplicate": True}

    plan = app.state.pipeline.plan(req.raw.strip())
    issues = [{"code": i.code, "message": i.message} for i in plan.issues]
    item = plan.items[0] if plan.items else None
    app.state.journal.append({
        "event": "ext_command", "adapter": req.adapter, "raw": req.raw,
        "msg_hash": req.msg_hash, "url": req.url,
        "target": item.target_name if item else None,
        "tier": item.tier if item else None,
        "action": item.action if item else None,
        "issues": issues,
    })
    if issues:
        reply = "[bridge] ✗ отклонено валидатором: " + \
                "; ".join(f"{i['code']}: {i['message']}" for i in issues)
    elif item:
        reply = (f"[bridge] план принят (НЕ исполнен): @{item.target_name} "
                 f"{item.tier}→{item.action} · {item.rule}. "
                 f"Исполнение — в панели: форма или карточка.")
    else:
        reply = "[bridge] план пуст — цель не распознана"
    return {"ok": True, "duplicate": False, "reply_text": reply}


class ExtExecRequest(ExtCommandRequest):
    wait_seconds: int = Field(default=45, ge=0, le=60)


@app.post("/ext/exec")
async def ext_exec(req: ExtExecRequest, request: Request, _: None = Depends(require_token)):
    """Команда из чата → полный цикл. auto/BYPASS → исполнение через общий
    _execute() (тот же путь, что и /api/exec/-approve/-edit — раньше здесь
    был отдельный инлайн-код с той же логикой, но без try/except SecretError);
    иначе карточка. Дедуп: то же сообщение в 90-секундном окне = дубль."""
    origin = request.headers.get("origin", "")
    if not origin.startswith("chrome-extension://"):
        raise HTTPException(403, f"bad origin: {origin or 'none'}")
    if app.state.paused:
        return {"ok": False, "reply_text": "[bridge] ⏸ пауза (kill switch) — /api/resume"}

    if _ext_dedup(req.msg_hash):
        return {"ok": True, "duplicate": True}

    raw = req.raw.strip()
    plan = app.state.pipeline.plan(raw)
    issues = [{"code": i.code, "message": i.message} for i in plan.issues]
    if issues or len(plan.items) != 1:
        reason = "; ".join(f"{i['code']}: {i['message']}" for i in issues) or \
                 "multi-target/@all — исполнение через панель"
        app.state.journal.append({"event": "ext_command", "adapter": req.adapter,
                                  "raw": raw, "msg_hash": req.msg_hash,
                                  "url": req.url, "rejected": reason})
        return {"ok": False, "reply_text": f"[bridge] ✗ отклонено: {reason}"}

    item = plan.items[0]
    bp = app.state.bypass
    bypass_exec = bp.active and _bypass_allows(item)

    if (item.action == "auto" and not bp.active) or (bp.active and bypass_exec):
        app.state.journal.append({"event": "ext_command", "adapter": req.adapter,
                                  "raw": raw, "msg_hash": req.msg_hash, "url": req.url,
                                  "target": item.target_name, "tier": item.tier,
                                  "action": item.action if bypass_exec else "auto",
                                  "executed": True, "bypass": bp.active})
        try:
            view = await _execute(app, raw, item, approved=True, wait_seconds=req.wait_seconds)
        except HTTPException as e:
            return {"ok": False, "reply_text": f"[bridge] {e.detail}"}

        exec_id = view["id"]
        if view["state"] in TERMINAL_STATES:
            reply = _format_chat_reply(item.target_name, plan.command,
                                        view["exit_code"], view["output_tail"])
        else:
            reply = (f"❯ {_short_cmd(plan.command)}\n"
                     f"⏳ не завершилась за {req.wait_seconds} с, терминал занят ({exec_id}); "
                     f"результата пока нет — не повторяй команду")

        app.state.bus.publish("exec_done", source="ext", adapter=req.adapter,
                              exec_id=exec_id, raw=raw, target=item.target_name,
                              state=view["state"], exit_code=view["exit_code"],
                              output_tail=view["output_tail"], reply_text=reply)
        return {"ok": True, "executed": True, "exec_id": exec_id, "reply_text": reply}

    # без bypass и не-auto → карточка (адресуется адаптеру-отправителю)
    bypass_soft = bp.active and bp.level == "soft"
    ap = app.state.approvals.add(raw, item, bypass_soft=bypass_soft)
    ap.meta["adapter"] = req.adapter
    app.state.history.add({"raw": raw, "target": item.target_name,
                           "state": "awaiting", "action": item.action,
                           "tier": item.tier})
    app.state.journal.append({"event": "approval_created", "approval_id": ap.id,
                              "raw": raw, "target": item.target_name,
                              "tier": item.tier, "action": item.action,
                              "source": "ext", "adapter": req.adapter})
    return {"ok": True, "executed": False, "approval_id": ap.id,
            "reply_text": (f"[bridge] @{item.target_name} {item.tier}→{item.action} — "
                           f"ждёт карточки в панели: введи пин {ap.code} и «Выполнить».")}


async def _wait_terminal(runner, exec_id: str, wait_seconds: int):
    deadline = asyncio.get_event_loop().time() + wait_seconds
    while asyncio.get_event_loop().time() < deadline:
        if runner.records[exec_id].state in TERMINAL_STATES:
            break
        await asyncio.sleep(0.2)
    return runner.records[exec_id]


class ExtFileRequest(BaseModel):
    path: str = Field(min_length=3, max_length=500)
    content: str = Field(max_length=2_000_000)
    url: str = Field(default="", max_length=500)


@app.post("/ext/file")
def ext_file(req: ExtFileRequest, request: Request, _: None = Depends(require_token)):
    """Доставка файла из чата → карточка (source=ext)."""
    origin = request.headers.get("origin", "")
    if not origin.startswith("chrome-extension://"):
        raise HTTPException(403, f"bad origin: {origin or 'none'}")
    if app.state.paused:
        return {"ok": False, "reply_text": "[bridge] ⏸ пауза — resume в панели"}
    try:
        ap = _create_file_approval(req.path, req.content, source="ext")
    except _FileValidationError as e:
        return {"ok": False, "reply_text": f"[bridge] ✗ {e}"}
    return {"ok": True, "approval_id": ap.id, "code": ap.code,
            "path": ap.meta["path"], "existed": ap.meta["existed"]}


@app.get("/api/boot")
def api_boot(request: Request):
    """Токен для авто-подхвата: панель (same-origin) и расширение
    (chrome-extension://<id>, ID фиксируется в конфиге). Origin ОБЯЗАТЕЛЕН —
    раньше его отсутствие полностью снимало проверку, и токен отдавался
    любому локальному вызывающему без единого условия (curl/Invoke-WebRequest
    по умолчанию Origin не шлют)."""    
    host = request.headers.get("host", "")
    origin = request.headers.get("origin", "")
    if not origin:
        raise HTTPException(403, "boot: origin required")
    ext_id = app.state.cfg["auth"].get("extension_id")

    # схема от прокси, если есть, иначе — из самого запроса
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    same_origin = origin == f"{proto}://{host}"
    from_extension = bool(ext_id) and origin == f"chrome-extension://{ext_id}"
    if not (same_origin or from_extension):
        raise HTTPException(403, "boot: origin not allowed")
    return {"token": app.state.cfg["auth"]["token"]}


# ВАЖНО: catch-all mount обязан быть ПОСЛЕДНИМ маршрутом в файле —
# всё, что зарегистрировано после него, никогда не получит запрос
app.mount("/", StaticFiles(directory=ROOT / "server" / "ui" / "static", html=True), name="static")


if __name__ == "__main__":
    cfg = load_config()
    try:
        uvicorn.run(app, host=cfg["server"]["host"], port=cfg["server"]["port"])
    except KeyboardInterrupt:
        pass