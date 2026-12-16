"""FastAPI-слой agent-bridge: приложение, lifespan, роуты."""
from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import os
import shutil
import subprocess
import time
import threading
import hashlib
import re
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from server.config import load_config, load_yaml, resolve_token
from server.router.pipeline import Pipeline
from server.router.policy import PolicyEngine, SessionStats
from server.router.secrets import SecretVault
from server.router.targets import TargetRegistry, parse_raw
from server.state.journal import Journal
from server.state.runner import TERMINAL_STATES, ExecRunner
from server.state.store import ApprovalStore
from server.terminal.session import TerminalSession

from server.runtime import (
    AllQueue, ApproveRequest, BypassRequest, BypassState, EditRequest,
    EventBus, ExecRequest, ExtCommandRequest, ExtExecRequest, ExtFileRequest,
    FileRequest, FileValidationError, HeartbeatRequest, History, RejectRequest,
    StatsResetRequest, TermResizeRequest, TypeRequest, _create_file_approval, _format_chat_reply,
    _plan_or_422, _raw_of, _short_cmd, atomic_write_text, bypass_allows, ctx, execute,
    ext_dedup, format_pending_reply, handle_jobs, is_jobs_command, on_exec_finish,
    publish_exec_done_event, rec_view,
)

ROOT = Path(__file__).resolve().parent.parent

def reload_config():
    """v0.6.0: динамическая перезагрузка hosts/secrets/policies."""
    try:
        vault = SecretVault(ROOT / "config" / "secrets.yaml")
        token = ((getattr(ctx, "cfg", None) or {}).get("auth") or {}).get("token")
        vault.add_mask_only("bridge_token", token)
        policies = load_yaml(ROOT / "config" / "policies.yaml")
        policy = PolicyEngine(policies)
        registry = TargetRegistry(ROOT / "config" / "hosts.yaml")
        pipeline = Pipeline(registry, policy, vault)
        
        ctx.vault = vault
        ctx.registry = registry
        ctx.pipeline = pipeline
        
        if ctx.runner:
            ctx.runner.mask_fn = vault.mask
            ctx.runner.output_mask_fn = vault.mask_output
        if ctx.approvals:
            ctx.approvals._mask = vault.mask
            
        print("[bridge] configs reloaded (hosts.yaml, secrets.yaml, policies.yaml)")
    except Exception as e:
        print(f"[bridge] config reload failed: {e}")

def _watch_configs():
    """Фоновый поток: следит за изменением конфигов и вызывает reload_config."""
    paths = [
        ROOT / "config" / "hosts.yaml",
        ROOT / "config" / "secrets.yaml",
        ROOT / "config" / "policies.yaml"
    ]
    mtimes = {}
    for p in paths:
        if p.exists():
            mtimes[p] = p.stat().st_mtime
            
    while True:
        time.sleep(2)
        changed = False
        for p in paths:
            try:
                if p.exists():
                    m = p.stat().st_mtime
                    if mtimes.get(p, 0) != m:
                        mtimes[p] = m
                        changed = True
                else:
                    mtimes.pop(p, None)
            except OSError:
                # файл исчез/пересоздаётся между exists() и stat() —
                # атомарная замена не должна убивать watcher
                continue
        if changed:
            try:
                reload_config()
            except Exception as e:
                print(f"[bridge] reload_config: {e!r}")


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
    ctx.cfg = cfg
    ctx.journal = Journal(Path(cfg["paths"]["log_dir"]))
    ctx.paused = False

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
    ctx.session = session

    vault = SecretVault(ROOT / "config" / "secrets.yaml")
    policies = load_yaml(ROOT / "config" / "policies.yaml")
    policy = PolicyEngine(policies)
    registry = TargetRegistry(ROOT / "config" / "hosts.yaml")
    ctx.pipeline = Pipeline(registry, policy, vault)
    ctx.stats = SessionStats()
    ctx.registry = registry
    ctx.vault = vault
    ctx.approvals = ApprovalStore(mask_fn=vault.mask)

    try:
        n_targets = len(registry.resolve("all")) + 1
    except Exception:
        n_targets = 1
    print(f"[bridge] роутинг: целей={n_targets}, секретов={len(vault._values)}")

    ctx.runner = ExecRunner(session, cfg, ctx.journal, mask_fn=vault.mask,
                            output_mask_fn=vault.mask_output)
    ctx.bus = EventBus()
    ctx.adapters = {}
    ctx.exec_adapters = {}
    ctx.exec_done_published = set()
    ctx.bypass = BypassState()
    ctx.history = History(Path(cfg["paths"]["log_dir"]), capacity=500)
    ctx.runner.on_finish = on_exec_finish
    ctx.all_queue = AllQueue()

    cfg["auth"]["token"] = resolve_token(cfg)
    # Токен из app.yaml не лежит в token.secret — добавляем его в mask-only,
    # чтобы он не утекал в журнал/подсказки, но не стал резолвимым алиасом.
    vault.add_mask_only("bridge_token", cfg["auth"]["token"])

    pid_path = Path(cfg["paths"]["log_dir"]) / "bridge.pid"
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text(str(os.getpid()))
    print(f"[bridge] PID: {os.getpid()} → {pid_path}")

    # v0.6.0: запуск фонового watcher конфигов
    threading.Thread(target=_watch_configs, daemon=True, name="cfg-watch").start()
    print("[bridge] watcher конфигов запущен (hot-reload hosts/secrets/policies)")

    print(f"[bridge] готов: http://{cfg['server']['host']}:{cfg['server']['port']}")
    yield
    session.close()

    pid_path = Path(cfg["paths"]["log_dir"]) / "bridge.pid"
    if pid_path.exists():
        pid_path.unlink()
        print("[bridge] PID-файл удалён")


app = FastAPI(title="agent-bridge", version="0.6.0", lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError):
    """422 на любые невалидные тела, включая lone surrogate.

    Стандартный обработчик FastAPI сериализует ошибки с ensure_ascii=False
    и падает на UnicodeEncodeError, если в input есть \ud800-\udfff.
    Здесь экранируем такие символы в JSON-escape и не превращаем 422 в 500.
    """
    payload = {"detail": jsonable_encoder(exc.errors())}
    return Response(json.dumps(payload, ensure_ascii=True),
                    status_code=422, media_type="application/json")

def _const_eq(a: str, b: str) -> bool:
    """compare_digest для произвольного Unicode (str-версия падает на non-ASCII)."""
    return hmac.compare_digest(str(a).encode("utf-8"), str(b).encode("utf-8"))


def require_token(request: Request) -> None:
    cfg = ctx.cfg
    hdr = request.headers.get(cfg["auth"]["header"], "")
    if not _const_eq(hdr, cfg["auth"]["token"]):
        raise HTTPException(403, "bad token")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://chat.z.ai", "https://www.chat.z.ai"],
    allow_methods=["GET"],
    allow_headers=["X-Bridge-Token"],
)

# ============================== Служебные =====================================
@app.post("/api/stats/reset")
def api_stats_reset(_: None = Depends(require_token)):
    ctx.stats.reset()
    return {"reset": True}

@app.get("/api/health")
def health(_: None = Depends(require_token)):
    s: TerminalSession = ctx.session
    r: ExecRunner = ctx.runner
    return {"pid": os.getpid(),
            "shell_alive": s.is_alive(), "ready": s.ready.is_set(),
            "busy": r.busy(), "current": r.current_id, "paused": ctx.paused,
            "events_len": ctx.bus._next_id - 1}

@app.get("/api/state")
def api_state(_: None = Depends(require_token)):
    s: TerminalSession = ctx.session
    r: ExecRunner = ctx.runner
    bp = ctx.bypass
    return {
        "health": {"shell_alive": s.is_alive(), "ready": s.ready.is_set(),
                   "busy": r.busy(), "current": r.current_id},
        "paused": ctx.paused,
        "bypass": {"active": bp.active, "level": bp.level,
                   "prod_ok": bp.prod_ok, "counter": bp.counter},
        "term": {"cols": s.cols, "rows": s.rows,
                 "stream_len": len(ctx.session.raw)},
        "stats": ctx.stats.view(),
        "pending": ctx.approvals.view(),
        "adapters": ctx.adapters,
        "recent": [rec_view(x, ctx.vault)
                   for x in list(r.records.values())[-15:][::-1]],
    }

# ================================= План =======================================
@app.post("/api/plan")
def api_plan(req: ExecRequest, _: None = Depends(require_token)):
    plan = ctx.pipeline.plan(_raw_of(req))
    return {
        "raw": plan.raw, "selector": plan.selector,
        "items": [{"target": i.target_name, "rewritten": i.rewritten,
                   "tier": i.tier, "action": i.action, "rule": i.rule}
                  for i in plan.items],
        "issues": [{"code": i.code, "message": i.message} for i in plan.issues],
    }

# ============================ Исполнение команд ===============================
@app.post("/api/exec")
async def api_exec(req: ExecRequest, _: None = Depends(require_token)):
    if ctx.paused:
        raise HTTPException(429, "paused (kill switch) — /api/resume")
    raw = _raw_of(req)
    plan = _plan_or_422(raw)

    bp = ctx.bypass
    bypass_soft = bp.active and bp.level == "soft"

    if len(plan.items) != 1:
        if not plan.selector.startswith("all"):
            raise HTTPException(422, "multi-target без @all-селектора не поддерживается")
        ap = ctx.approvals.add(raw, item=None, kind="all",
                               rewritten_masked=f"{len(plan.items)} целей: " +
                               ", ".join("@" + i.target_name for i in plan.items),
                               bypass_soft=bypass_soft)
        ap.meta["plan"] = plan
        ctx.history.add({"raw": raw, "target": ", ".join("@" + i.target_name for i in plan.items),
                         "state": "awaiting", "action": "series",
                         "tier": "multi"})
        ctx.journal.append({"event": "approval_created", "approval_id": ap.id,
                            "raw": raw, "kind": "all",
                            "targets": [i.target_name for i in plan.items],
                            "source": "panel"})
        return {"status": "awaiting_approval", "approval_id": ap.id, "code": ap.code,
                "targets": [i.target_name for i in plan.items]}

    item = plan.items[0]

    if item.action != "auto" and not bypass_allows(item):
        ap = ctx.approvals.add(raw, item, bypass_soft=bypass_soft)
        ctx.history.add({"raw": raw, "target": item.target_name,
                         "state": "awaiting", "action": item.action,
                         "tier": item.tier})
        ctx.journal.append({
            "event": "approval_created", "approval_id": ap.id, "raw": raw,
            "target": item.target_name, "tier": item.tier, "action": item.action})
        return {"status": "awaiting_approval", "approval_id": ap.id,
                "code": ap.code, "target": item.target_name,
                "tier": ap.tier, "action": ap.action, "rewritten": ap.rewritten_masked}
    return await execute(raw, item, approved=True, wait_seconds=req.wait_seconds)

@app.post("/api/approve")
async def api_approve(req: ApproveRequest, _: None = Depends(require_token)):
    if ctx.paused:
        raise HTTPException(429, "paused (kill switch) — /api/resume")
    if ctx.approvals.is_locked(req.id):
        raise HTTPException(403, "карточка заблокирована после неверных попыток — создай новую")
    ap = ctx.approvals.pop(req.id)
    if not ap:
        ctx.journal.append({"event": "approve_miss", "approval_id": req.id})
        return {"status": "already_done", "approval_id": req.id}
    # Текущее состояние bypass, а не только состояние на момент создания
    # карточки: после /api/bypass/off открытая soft-карточка снова требует пин.
    bypass_now = (ap.item is not None and bypass_allows(ap.item)) or (
        ap.item is None and ctx.bypass.active
        and ctx.bypass.level in ("soft", "full")
    )
    if ap.action == "confirm_id" and not bypass_now:
        typed = (req.typed or "").strip().lower()
        if not typed or not _const_eq(typed, ap.code):
            ap.attempts += 1
            if ap.attempts >= ApprovalStore.MAX_PIN_ATTEMPTS:
                ctx.approvals.lock(ap)
                ctx.journal.append({"event": "approval_locked",
                                    "approval_id": ap.id,
                                    "attempts": ap.attempts})
                raise HTTPException(
                    403, "карточка заблокирована после неверных попыток — создай новую")
            ctx.approvals.add_back(ap)
            raise HTTPException(403, "неверный пин карточки — повтори ввод")

    if ap.kind == "file":
        resolved = ap.content or ""
        dest = Path(ap.meta["path"])
        backup = None
        try:
            if ap.meta.get("existed") and dest.exists():
                bdir = Path(ctx.cfg["paths"]["log_dir"]) / "backups"
                bdir.mkdir(parents=True, exist_ok=True)
                backup = bdir / f"{time.strftime('%Y%m%d_%H%M%S')}_{dest.name}"
                shutil.copy2(dest, backup)
            atomic_write_text(dest, resolved)
        except Exception as e:
            ctx.approvals.add_back(ap)
            ctx.journal.append({"event": "file_write_failed", "approval_id": ap.id,
                                "path": str(dest), "error": repr(e)})
            raise HTTPException(500, f"не удалось записать файл: {e}")
        res = {"written": str(dest), "backup": str(backup) if backup else None,
               "bytes": len(resolved.encode("utf-8"))}
        ctx.bus.publish("file_done", path=str(dest), backup=res["backup"],
                        bytes=res["bytes"], sha256=ap.meta.get("sha256"))
        ctx.history.add({"raw": f"@file {ap.meta['path']}", "target": "local",
                         "state": "written", "exit_code": 0, "tier": "file"})
        ctx.journal.append({"event": "file_written", "approval_id": ap.id,
                            "path": str(dest), "backup": res["backup"],
                            "bytes": res["bytes"]})
        return res

    if ap.kind == "all":
        plan = ap.meta.get("plan")
        ctx.journal.append({"event": "approval_approved", "approval_id": ap.id,
                            "raw": ap.raw, "kind": "all",
                            "bypass_soft": ap.bypass_soft})
        results = await ctx.all_queue.run(plan, approved=True,
                                          wait_seconds=req.wait_seconds or 60)
        return {"status": "all_done", "results": results}

    runner: ExecRunner = ctx.runner
    if runner.busy():
        ctx.approvals.add_back(ap)
        ctx.journal.append({"event": "approve_busy", "approval_id": ap.id, "raw": ap.raw})
        raise HTTPException(409, f"terminal busy: {runner.current_id} — карточка возвращена в очередь, повтори позже")
    if not ctx.session.is_alive():
        ctx.approvals.add_back(ap)
        raise HTTPException(503, "shell-сессия мертва — нужен перезапуск сервера")

    ctx.journal.append({"event": "approval_approved", "approval_id": ap.id,
                        "raw": ap.raw, "edited": ap.edited,
                        "bypass_soft": ap.bypass_soft})
    _, clean_cmd = parse_raw(ap.raw)
    try:
        res = await execute(ap.raw, ap.item, approved=True,
                            wait_seconds=req.wait_seconds,
                            adapter=ap.meta.get("adapter"),
                            source="approve", display_cmd=clean_cmd)
    except Exception:
        # Карточка уже изъята из очереди: при ошибке исполнения возвращаем её,
        # чтобы подтверждение не пропало.
        ctx.approvals.add_back(ap)
        raise
    if res["state"] in TERMINAL_STATES:
        reply_text = _format_chat_reply(ap.item.target_name, clean_cmd,
                                        res["exit_code"], res["output_tail"])
        publish_exec_done_event(
            res["id"], adapter=ap.meta.get("adapter"), source="approve",
            raw=ap.raw, target=ap.item.target_name, state=res["state"],
            exit_code=res["exit_code"], output_tail=res["output_tail"],
            reply_text=reply_text)
    return res

@app.post("/api/reject")
def api_reject(req: RejectRequest, _: None = Depends(require_token)):
    ap = ctx.approvals.pop(req.id)
    if not ap:
        raise HTTPException(404, "unknown approval")
    ctx.history.add({"raw": ap.raw,
                     "target": ap.item.target_name if ap.item else "local",
                     "state": "rejected",
                     "tier": ap.item.tier if ap.item else "unknown"})
    ctx.bus.publish("rejected", approval_id=ap.id, raw=ap.raw,
                    adapter=ap.meta.get("adapter"))
    ctx.journal.append({"event": "approval_rejected", "approval_id": ap.id, "raw": ap.raw})
    return {"rejected": ap.id}

@app.post("/api/edit")
async def api_edit(req: EditRequest, _: None = Depends(require_token)):
    if ctx.paused:
        raise HTTPException(429, "paused (kill switch) — /api/resume")
    ap = ctx.approvals.get(req.id)
    if not ap:
        raise HTTPException(404, "unknown approval")
    plan = _plan_or_422(req.raw.strip())
    if len(plan.items) != 1:
        raise HTTPException(422, "multi-target не поддерживается в одной карточке")
    item = plan.items[0]
    if item.action == "auto":
        if not ctx.approvals.pop(req.id):
            raise HTTPException(404, "unknown approval")
        ctx.journal.append({"event": "approval_edited", "approval_id": ap.id,
                            "raw_old": ap.raw, "raw_new": req.raw, "became_auto": True})
        return await execute(req.raw.strip(), item, approved=True, wait_seconds=15)
    updated = ctx.approvals.update(req.id, req.raw.strip(), item)
    if not updated:
        raise HTTPException(404, "unknown approval")
    ctx.journal.append({"event": "approval_edited", "approval_id": ap.id,
                        "raw_old": ap.raw, "raw_new": req.raw})
    return {"edited": updated.id, "action": updated.action, "rewritten": updated.rewritten_masked}

# ============================ Kill / resume ===================================
@app.post("/api/kill")
def api_kill(_: None = Depends(require_token)):
    # paused — первым: новые запросы должны видеть kill-switch сразу,
    # не дожидаясь interrupt/clear.
    ctx.paused = True
    interrupted = ctx.runner.interrupt()
    cleared = ctx.approvals.clear()
    ctx.bypass.off()
    ctx.journal.append({"event": "kill", "interrupted": interrupted,
                        "cleared": cleared, "bypass": "off"})
    ctx.bus.publish("killed", interrupted=interrupted, cleared=cleared)
    return {"paused": True, "interrupted": interrupted, "cleared": cleared}

@app.post("/api/resume")
def api_resume(_: None = Depends(require_token)):
    ctx.paused = False
    ctx.journal.append({"event": "resume"})
    return {"paused": False}

# ================================ BYPASS ======================================
@app.post("/api/bypass/on")
def api_bypass_on(req: BypassRequest, _: None = Depends(require_token)):
    if ctx.paused:
        raise HTTPException(429, "paused (kill switch) — /api/resume")
    bp = ctx.bypass
    bp.on(req.level, req.prod_ok)
    ctx.journal.append({"event": "bypass_on", "level": req.level,
                        "prod_ok": req.prod_ok})
    ctx.bus.publish("bypass_on", level=req.level, prod_ok=req.prod_ok)
    return {"bypass": "on", "level": req.level, "prod_ok": req.prod_ok}

@app.post("/api/bypass/off")
def api_bypass_off(_: None = Depends(require_token)):
    bp = ctx.bypass
    was = bp.active
    bp.off()
    ctx.journal.append({"event": "bypass_off"})
    if was:
        ctx.bus.publish("bypass_off")
    return {"bypass": "off"}

# ================================ Терминал ====================================
@app.get("/api/term")
async def api_term(request: Request, since: int = -1, _: None = Depends(require_token)):
    ROTATE_SEC = 25.0
    async def gen():
        raw = ctx.session.raw
        last_id = request.headers.get("last-event-id")
        if last_id is not None:
            try: pos = int(last_id)
            except ValueError: pos = max(0, len(raw) - 4096)
        else:
            pos = max(0, len(raw) - 4096) if since < 0 else max(since, 0)
        if since < 0 and last_id is None:
            txt, end = raw.since_pair(pos)
            nl = txt.find("\n")
            if nl > 0: pos += nl + 1
        deadline = time.monotonic() + ROTATE_SEC
        last_beat = time.monotonic()
        while True:
            if await request.is_disconnected(): return
            chunk, end = raw.since_pair(pos)
            if end > pos:
                pos = end
                last_beat = time.monotonic()
                yield f"id: {pos}\ndata: {json.dumps({'d': chunk})}\n\n"
            elif time.monotonic() - last_beat > 15:
                yield ": ping\n\n"
                last_beat = time.monotonic()
            if time.monotonic() > deadline: return
            await asyncio.sleep(0.08)
    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

@app.get("/api/exec/{exec_id}")
def api_exec_get(exec_id: str, _: None = Depends(require_token)):
    rec = ctx.runner.records.get(exec_id)
    if not rec: raise HTTPException(404, "unknown exec_id")
    return rec_view(rec, ctx.vault)

@app.get("/api/execs")
def api_execs(_: None = Depends(require_token)):
    return [rec_view(r, ctx.vault) for r in ctx.runner.records.values()]

@app.post("/api/type")
def api_type(req: TypeRequest, _: None = Depends(require_token)):
    if ctx.paused:
        raise HTTPException(429, "paused (kill switch) — /api/resume")
    if req.text:
        try: ctx.runner.type_text(req.text, req.submit)
        except RuntimeError as e: raise HTTPException(503, str(e))
    return {"ok": True}

@app.post("/api/term/resize")
def api_term_resize(req: TermResizeRequest, _: None = Depends(require_token)):
    """Auto-fit панели: размер xterm.js → setwinsize реального ConPTY."""
    ctx.session.resize(req.rows, req.cols)
    return {"cols": ctx.session.cols, "rows": ctx.session.rows}

@app.post("/api/interrupt")
def api_interrupt(_: None = Depends(require_token)):
    return {"interrupted": ctx.runner.interrupt()}

@app.get("/api/screen")
def api_screen(lines: int = 30, _: None = Depends(require_token)):
    return {"lines": ctx.session.tail_lines(min(max(lines, 1), 200))}

# ================================ Файлы =======================================
@app.post("/api/file")
def api_file(req: FileRequest, _: None = Depends(require_token)):
    if ctx.paused: raise HTTPException(429, "paused (kill switch) — /api/resume")
    if req.target != "local": raise HTTPException(422, "доставка на ssh-цели — этап 4")
    try: ap = _create_file_approval(req.path, req.content)
    except FileValidationError as e: raise HTTPException(422, str(e))
    return {"status": "awaiting_approval", "approval_id": ap.id, "code": ap.code,
            "path": ap.meta["path"], "existed": ap.meta["existed"]}

# ================================ История =====================================
@app.get("/api/history")
def api_history(q: str = "", limit: int = 150, _: None = Depends(require_token)):
    return {"items": ctx.history.view(q or None, max(0, min(limit, 1000)))}

@app.post("/api/history/clear")
def api_history_clear(_: None = Depends(require_token)):
    ctx.history.clear_view()
    return {"cleared": True}

# ============================= ext-эндпоинты ==================================
@app.post("/ext/heartbeat")
def ext_heartbeat(req: HeartbeatRequest, _: None = Depends(require_token)):
    ctx.adapters[req.adapter] = {"selectors_ok": req.selectors_ok, "url": req.url, "ts": time.time()}
    return {"ok": True}

async def _ext_event_stream(request: Request, since: int):
    ROTATE_SEC = 25.0
    pos = max(0, since)
    deadline = time.monotonic() + ROTATE_SEC
    while True:
        if await request.is_disconnected():
            return
        for e in ctx.bus.since(pos):
            pos = e["id"]
            yield f"id: {pos}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n"
        if time.monotonic() > deadline:
            return
        if not ctx.bus.since(pos):
            # Не блокировать event-loop: EventBus.wait_async уходит в поток.
            await ctx.bus.wait_async(0.3)
        await asyncio.sleep(0.05)


@app.get("/ext/events")
async def ext_events(request: Request, since: int = 0, _: None = Depends(require_token)):
    return StreamingResponse(_ext_event_stream(request, since),
                             media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})

@app.get("/ext/events_since/{since}")
def ext_events_since(since: int, _: None = Depends(require_token)):
    return {"events": ctx.bus.since(max(0, since))}

@app.get("/ext/adapters")
def ext_adapters(_: None = Depends(require_token)):
    """Отдаёт config/adapters.json для динамического обновления селекторов."""
    path = ROOT / "config" / "adapters.json"
    if not path.exists(): return {"error": "adapters.json not found"}
    try: return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e: return {"error": str(e)}

def _extension_ids() -> set[str]:
    """Разрешённые ID расширения: строка или список из config/auth.

    Chrome вычисляет ID распакованного расширения от пути к папке, поэтому
    при переносе проекта ID меняется. Список позволяет держать старый и
    новый ID одновременно, не ослабляя allowlist до «любого расширения».
    """
    auth = (ctx.cfg or {}).get("auth") or {}
    raw = auth.get("extension_ids")
    if raw is None:
        raw = auth.get("extension_id")
    if isinstance(raw, str):
        raw = [raw]
    return {str(x).strip() for x in (raw or []) if str(x).strip()}


def _require_extension(request: Request) -> None:
    """Проверить, что запрос пришёл от настроенного расширения Chrome.

    Без extension_id /ext/* закрыт (fail-closed): иначе любое стороннее
    расширение могло бы исполнять команды.
    """
    ext_ids = _extension_ids()
    origin = request.headers.get("origin", "")
    provided = request.headers.get("x-bridge-extension-id", "")
    if not ext_ids:
        raise HTTPException(403, "extension_id не настроен — /ext/* закрыт")
    allowed_origins = {f"chrome-extension://{eid}" for eid in ext_ids}
    if origin not in allowed_origins and provided not in ext_ids:
        raise HTTPException(403, f"bad origin: {origin or 'none'}")


@app.post("/ext/command")
def ext_command(req: ExtCommandRequest, request: Request, _: None = Depends(require_token)):
    _require_extension(request)
    if ext_dedup(req.msg_hash): return {"ok": True, "duplicate": True}
    plan = ctx.pipeline.plan(req.raw.strip())
    issues = [{"code": i.code, "message": i.message} for i in plan.issues]
    item = plan.items[0] if plan.items else None
    ctx.journal.append({"event": "ext_command", "adapter": req.adapter, "raw": req.raw,
                        "msg_hash": req.msg_hash, "url": req.url,
                        "target": item.target_name if item else None,
                        "tier": item.tier if item else None,
                        "action": item.action if item else None, "issues": issues})
    if issues: reply = "[bridge] ✗ отклонено валидатором: " + "; ".join(f"{i['code']}: {i['message']}" for i in issues)
    elif item: reply = f"[bridge] план принят (НЕ исполнен): @{item.target_name} {item.tier}→{item.action} · {item.rule}. Исполнение — в панели."
    else: reply = "[bridge] план пуст — цель не распознана"
    return {"ok": True, "duplicate": False, "reply_text": reply}

@app.post("/ext/exec")
async def ext_exec(req: ExtExecRequest, request: Request, _: None = Depends(require_token)):
    _require_extension(request)
    if ctx.paused: return {"ok": False, "reply_text": "[bridge] ⏸ пауза (kill switch) — /api/resume"}
    
    raw = (req.raw or "").strip()
    if not raw:
        return {"ok": False, "reply_text": "[bridge] ✗ пустая команда"}
    m = is_jobs_command(raw)
    if m: return await handle_jobs(op=m.group("op"), exec_id=m.group("exec_id"), arg=m.group("arg") or "", adapter=req.adapter, target=m.group("target"))
    if ext_dedup(req.msg_hash): return {"ok": True, "duplicate": True}

    plan = ctx.pipeline.plan(raw)
    issues = [{"code": i.code, "message": i.message} for i in plan.issues]
    if issues or len(plan.items) != 1:
        reason = "; ".join(f"{i['code']}: {i['message']}" for i in issues) or "multi-target/@all — исполнение через панель"
        ctx.journal.append({"event": "ext_command", "adapter": req.adapter, "raw": raw, "msg_hash": req.msg_hash, "url": req.url, "rejected": reason})
        return {"ok": False, "reply_text": f"[bridge] ✗ отклонено: {reason}"}

    item = plan.items[0]
    bp = ctx.bypass
    bypass_exec = bp.active and bypass_allows(item)

    if (item.action == "auto" and not bp.active) or (bp.active and bypass_exec):
        ctx.journal.append({"event": "ext_command", "adapter": req.adapter, "raw": raw, "msg_hash": req.msg_hash, "url": req.url,
                            "target": item.target_name, "tier": item.tier, "action": item.action if bypass_exec else "auto",
                            "executed": True, "bypass": bp.active})
        try:
            view = await execute(raw, item, approved=True,
                                 wait_seconds=req.wait_seconds,
                                 adapter=req.adapter, source="ext",
                                 display_cmd=plan.command)
        except HTTPException as e: return {"ok": False, "reply_text": f"[bridge] {e.detail}"}
        
        exec_id = view["id"]
        if view["state"] in TERMINAL_STATES:
            reply = _format_chat_reply(item.target_name, plan.command, view["exit_code"], view["output_tail"])
            publish_exec_done_event(
                exec_id, adapter=req.adapter, source="ext", raw=raw,
                target=item.target_name, state=view["state"],
                exit_code=view["exit_code"], output_tail=view["output_tail"],
                reply_text=reply)
        else:
            # Нетерминальное состояние: extension сама опросит jobs status/wait
            # и получит exec_done только по факту завершения; on_finish также
            # дошлёт финальный exec_done, если команда завершится позже.
            reply = format_pending_reply(plan.command, view, exec_id, req.wait_seconds)
        return {"ok": True, "executed": True, "exec_id": exec_id, "reply_text": reply}

    bypass_soft = bp.active and bp.level == "soft"
    ap = ctx.approvals.add(raw, item, bypass_soft=bypass_soft)
    ap.meta["adapter"] = req.adapter
    ctx.history.add({"raw": raw, "target": item.target_name, "state": "awaiting", "action": item.action, "tier": item.tier})
    ctx.journal.append({"event": "approval_created", "approval_id": ap.id, "raw": raw, "target": item.target_name,
                        "tier": item.tier, "action": item.action, "source": "ext", "adapter": req.adapter})
    return {"ok": True, "executed": False, "approval_id": ap.id,
            "reply_text": f"[bridge] @{item.target_name} {item.tier}→{item.action} — ждёт карточки в панели: пин показан на карточке, затем «Выполнить»."}

@app.post("/ext/file")
def ext_file(req: ExtFileRequest, request: Request, _: None = Depends(require_token)):
    _require_extension(request)
    if ctx.paused: return {"ok": False, "reply_text": "[bridge] ⏸ пауза — resume в панели"}
    try: ap = _create_file_approval(req.path, req.content, source="ext")
    except FileValidationError as e: return {"ok": False, "reply_text": f"[bridge] ✗ {e}"}
    return {"ok": True, "approval_id": ap.id, "code": ap.code, "path": ap.meta["path"], "existed": ap.meta["existed"]}

@app.get("/api/boot")
def api_boot(request: Request):
    host = request.headers.get("host", "")
    # DNS-rebinding: Host управляется атакующей страницей, поэтому нельзя
    # строить self_origin из произвольного Host и доверять Sec-Fetch-Site.
    # Панель ходит на loopback (или на явно заданный bind-host).
    srv = ctx.cfg.get("server") or {}
    bind_host = str(srv.get("host") or "127.0.0.1").strip("[]").lower()
    hostname = (request.url.hostname or "").lower()
    allowed = {"127.0.0.1", "localhost", "::1"}
    if bind_host not in ("", "0.0.0.0", "::"):
        allowed.add(bind_host)
    host_ok = hostname in allowed
    if not host_ok and bind_host in ("0.0.0.0", "::"):
        # При слушании на всех интерфейсах разрешаем только IP-литералы:
        # DNS-имя может быть rebinding-доменом.
        try:
            ipaddress.ip_address(hostname)
            host_ok = True
        except ValueError:
            host_ok = False
    if not host_ok:
        print(f"[boot] 403 host={host!r}", flush=True)
        raise HTTPException(403, "boot: host not allowed")

    origin = request.headers.get("origin", "")
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    self_origin = f"{proto}://{host}"
    referer = request.headers.get("referer", "")
    fetch_site = request.headers.get("sec-fetch-site", "")

    same_origin = origin == self_origin

    # Панель делает same-origin fetch("/api/boot"). Chromium для такого GET
    # не отправляет Origin, но добавляет Sec-Fetch-Site: same-origin
    # (Referer оставляем для браузеров без Sec-Fetch-*).
    if not origin:
        same_origin = (
            fetch_site == "same-origin"
            or referer == self_origin
            or referer.startswith(self_origin + "/")
        )

    ext_ids = _extension_ids()
    # Service worker расширения на Chrome может не отправлять Origin/Referer
    # (Sec-Fetch-Site: none), поэтому расширение явно присылает свой ID.
    # Веб-страница такой заголовок добавить не может: на кросс-доменный
    # запрос уйдёт preflight, который CORS-middleware отклонит.
    ext_header = request.headers.get("x-bridge-extension-id", "")
    allowed_origins = {f"chrome-extension://{eid}" for eid in ext_ids}
    from_extension = origin in allowed_origins or ext_header in ext_ids
    if not (same_origin or from_extension):
        print(
            f"[boot] 403 origin={origin!r} referer={referer!r} "
            f"sec-fetch-site={fetch_site!r} ext-id={ext_header!r} "
            f"allowed-ext-ids={sorted(ext_ids)!r} host={host!r}",
            flush=True,
        )
        raise HTTPException(403, "boot: origin not allowed")
    return {"token": ctx.cfg["auth"]["token"]}

app.mount("/", StaticFiles(directory=ROOT / "server" / "ui" / "static", html=True), name="static")

if __name__ == "__main__":
    cfg = load_config()
    try: uvicorn.run(app, host=cfg["server"]["host"], port=cfg["server"]["port"])
    except KeyboardInterrupt: pass