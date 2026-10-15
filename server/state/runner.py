"""Наблюдатель команды: отправка в сессию и контроль завершения.

Состояния (терминальные — DONE/TIMEOUT/INTERRUPTED/ERROR):
RUNNING → NEEDS_INPUT → (ввод человеком в терминал или через /api/type) → DONE
RUNNING → TIMEOUT | INTERRUPTED

Чтение вывода — ТОЛЬКО через session.capture (append-only поток).
Экран pyte — для глаз (/api/screen), логике не нужен.
Секреты: всё, что пишется в журнал, проходит через mask_fn.

v0.4.3: output_tail обновляется на каждом тике _watch (rate-limit ~1с),
чтобы pending-ответы (jobs status/wait, формат незавершённой команды)
показывали актуальный хвост потока, а не «(нет вывода)» до завершения.

v0.4.4: в ExecRecord добавлено поле `raw` — исходная команда, как её
получил мост (с @target-префиксом). Нужно, чтобы handle_jobs мог
публиковать exec_done через шину с тем же raw, что и обычный exec:
content.js рендерит ❯ <short_cmd(raw)>, а не rewritten ssh-обёртку.
"""
from __future__ import annotations
import threading
import time
import uuid
import subprocess
from dataclasses import dataclass, field
from server.terminal.marker import clean_output, guess_prompt
from server.terminal.wrapper import build_wrapped, find_marker, mask_markers, new_nonce

TERMINAL_STATES = {"DONE", "TIMEOUT", "INTERRUPTED", "ERROR"}


@dataclass
class ExecRecord:
    id: str
    command: str                    # rewritten (то, что реально ушло в shell)
    raw: str = ""                   # v0.4.4: исходная команда с @target — для chat-reply
    state: str = "RUNNING"
    nonce: str = ""
    exit_code: int | None = None
    output_tail: str | None = None
    prompt_hint: str | None = None
    created: float = field(default_factory=time.time)
    finished: float | None = None
    # v0.4.3: метка последнего обновления output_tail — rate-limit ~1с,
    # чтобы не гонять clean_output на каждом тике 0.15с.
    _last_tail_at: float = field(default=0.0, repr=False)


class ExecRunner:
    def __init__(self, session, cfg: dict, journal, mask_fn=None):
        self.session = session
        self.cfg = cfg
        self.journal = journal
        self.mask_fn = mask_fn or (lambda s: s)
        self.records: dict[str, ExecRecord] = {}
        self.current_id: str | None = None
        self._cancel = threading.Event()
        self._start_pos = 0

    def busy(self) -> bool:
        return self.current_id is not None

    def start(self, command: str, raw: str = "") -> str:
        """Запустить команду. `raw` — исходная команда с @target (для отчётов
        в чат); если не задана — считается равной `command` (обратная совместимость)."""
        if self.busy():
            raise RuntimeError("terminal busy")
        exec_id = f"cmd_{uuid.uuid4().hex[:10]}"
        nonce = new_nonce()
        rec = ExecRecord(id=exec_id, command=command, raw=raw or command, nonce=nonce)
        self.records[exec_id] = rec
        self.current_id = exec_id
        self._cancel.clear()
        self._start_pos = len(self.session.capture)
        self.session.write(build_wrapped(command, nonce))
        self.journal.append({"event": "exec_start", "exec_id": exec_id,
                             "command": self.mask_fn(command)})
        threading.Thread(target=self._watch, args=(rec,), daemon=True,
                         name=f"watch-{exec_id}").start()
        return exec_id

    def interrupt(self) -> bool:
        if not self.busy():
            return False
        self._cancel.set()
        self.session.write("\x03")  # Ctrl+C
        # процессы, игнорирующие Ctrl+C (gsudo с долгим повышенным потомком,
        # wsl.exe, долгий .NET-вызов), добиваем через 2с; сам shell остаётся жив
        threading.Timer(2.0, self._kill_children).start()
        return True

    def _kill_children(self) -> None:
        """Убивает ПРЯМЫХ потомков shell (не сам shell) — приглашение возвращается.
        Не трогаем, если за эти 2с уже стартовала новая команда."""
        if self.busy():
            return
        pid = getattr(self.session.proc, "pid", None)
        if not pid:
            return
        ps = ("Get-CimInstance Win32_Process -Filter 'ParentProcessId=%d' | "
              "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % pid)
        try:
            subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.journal.append({"event": "kill_children", "shell_pid": pid})
        except Exception as e:
            print(f"[bridge] kill_children: {e!r}")

    def type_text(self, text: str, submit: bool = True) -> None:
        """Ручной ввод в живую сессию (пароли, ответы, свои команды)."""
        if not self.session.is_alive():
            raise RuntimeError("shell-сессия мертва — нужен перезапуск сервера")
        self.session.write(text + ("\n" if submit else ""))

    # -- внутреннее --

    def _watch(self, rec: ExecRecord) -> None:
        t = self.cfg["terminal"]
        tail_n = self.cfg["output"]["tail_lines"]
        deadline = time.monotonic() + t["hard_timeout"]
        try:
            while True:
                time.sleep(0.15)
                if self._cancel.is_set():
                    self._finish(rec, "INTERRUPTED", tail_n)
                    return
                piece = self.session.capture.since(self._start_pos)

                rc = find_marker(piece, rec.nonce)
                if rc is not None:
                    rec.exit_code = rc
                    self._finish(rec, "DONE", tail_n)
                    return

                if not self.session.is_alive():
                    self._finish(rec, "ERROR", tail_n,
                                extra_note="[bridge] shell-сессия завершилась аварийно во время "
                                           "исполнения этой команды — нужен перезапуск сервера")
                    return

                if time.monotonic() > deadline:
                    self._finish(rec, "TIMEOUT", tail_n)
                    return

                # v0.4.3: обновляем output_tail на каждом тике, но не чаще раза
                # в секунду. Иначе pending-ответы (jobs status/wait) и формат
                # незавершённой команды показывали бы «(нет вывода)».
                now = time.monotonic()
                if now - rec._last_tail_at >= 1.0:
                    try:
                        lines = clean_output(piece, rec.command, rec.nonce)
                        if lines:
                            rec.output_tail = self.mask_fn(
                                mask_markers("\n".join(lines[-tail_n:])))
                    except Exception as e:
                        print(f"[bridge] _watch tail update: {e!r}")
                    rec._last_tail_at = now

                if self.session.quiet_seconds() >= t["quiet_timeout"]:
                    guess = guess_prompt(piece[-240:])
                    if guess:
                        if rec.state != "NEEDS_INPUT" or rec.prompt_hint != guess.line:
                            rec.state = "NEEDS_INPUT"
                            rec.prompt_hint = guess.line
                            self.journal.append({
                                "event": "needs_input", "exec_id": rec.id,
                                "kind": guess.kind, "line": self.mask_fn(guess.line),
                            })
                    elif rec.state == "NEEDS_INPUT":
                        rec.state = "RUNNING"  # приглашение исчезло — ввод принят
        finally:
            if self.current_id == rec.id:
                self.current_id = None

    def _finish(self, rec: ExecRecord, state: str, tail_n: int, extra_note: str | None = None) -> None:
        lines = clean_output(self.session.capture.since(self._start_pos),
                             rec.command, rec.nonce)
        if extra_note:
            lines = lines + [extra_note]
        rec.state = state
        rec.finished = time.time()
        rec.output_tail = self.mask_fn(mask_markers("\n".join(lines[-tail_n:])))
        self.journal.append({
            "event": "exec_end", "exec_id": rec.id, "state": state,
            "exit_code": rec.exit_code,
            "output_tail": rec.output_tail,
        })