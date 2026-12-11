"""Наблюдатель команды: отправка в сессию и контроль завершения."""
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
    command: str                    # rewritten с подставленными секретами
    raw: str = ""
    state: str = "RUNNING"
    nonce: str = ""
    exit_code: int | None = None
    output_tail: str | None = None
    prompt_hint: str | None = None
    created: float = field(default_factory=time.time)
    finished: float | None = None
    _last_tail_at: float = field(default=0.0, repr=False)
    # v0.5.8: алиасы секретов, подставленных в эту команду
    used_aliases: set[str] = field(default_factory=set)


class ExecRunner:
    MAX_RECORDS = 500

    def __init__(self, session, cfg: dict, journal, mask_fn=None,
                 output_mask_fn=None):
        self.session = session
        self.cfg = cfg
        self.journal = journal
        self.mask_fn = mask_fn or (lambda s, a=None: s)
        self.output_mask_fn = output_mask_fn or self.mask_fn
        self.records: dict[str, ExecRecord] = {}
        self.current_id: str | None = None
        self._id_lock = threading.Lock()
        # Колбэк для History: команда могла попасть в историю как RUNNING
        # (wait_seconds истёк раньше завершения), и её нужно дозаписать.
        self.on_finish = None
        self._cancel = threading.Event()
        self._start_pos = 0

    def busy(self) -> bool:
        return self.current_id is not None

    def start(self, command: str, raw: str = "", used_aliases: set[str] | None = None) -> str:
        if self.busy():
            raise RuntimeError("terminal busy")
        exec_id = f"cmd_{uuid.uuid4().hex[:10]}"
        nonce = new_nonce()
        rec = ExecRecord(id=exec_id, command=command, raw=raw or command, nonce=nonce,
                         used_aliases=used_aliases or set())
        self.records[exec_id] = rec
        self.current_id = exec_id
        self._evict_records()
        try:
            self._cancel.clear()
            self._start_pos = len(self.session.capture)
            # Журнал — до записи в PTY: сбой логирования не должен
            # запускать команду, которую никто не отследит.
            self.journal.append({"event": "exec_start", "exec_id": exec_id,
                                 "command": self.mask_fn(command, rec.used_aliases)})
            self.session.write(build_wrapped(command, nonce))
            threading.Thread(target=self._watch, args=(rec,), daemon=True,
                             name=f"watch-{exec_id}").start()
        except Exception as e:
            rec.state = "ERROR"
            rec.finished = time.time()
            with self._id_lock:
                if self.current_id == exec_id:
                    self.current_id = None
            try:
                self.journal.append({"event": "exec_start_failed",
                                     "exec_id": exec_id, "error": repr(e)})
            except Exception:
                pass
            raise
        return exec_id

    def _evict_records(self) -> None:
        """Не даём словарю записей расти бесконечно.

        Удаляем только завершённые записи (текущая и RUNNING не трогаем),
        начиная с самых старых.
        """
        if len(self.records) <= self.MAX_RECORDS:
            return
        finished = [rid for rid, r in self.records.items()
                    if rid != self.current_id and r.state in TERMINAL_STATES]
        excess = len(self.records) - self.MAX_RECORDS
        for rid in finished[:excess]:
            self.records.pop(rid, None)

    def interrupt(self) -> bool:
        if not self.busy():
            return False
        self._cancel.set()
        self.session.write("\x03")
        threading.Timer(2.0, self._kill_children).start()
        return True

    def _kill_children(self) -> None:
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
        if not self.session.is_alive():
            raise RuntimeError("shell-сессия мертва — нужен перезапуск сервера")
        self.session.write(text + ("\n" if submit else ""))

    def type_current(self, exec_id: str, text: str, submit: bool = True) -> bool:
        """Атомарно: команда всё ещё активна и ждёт ввода → отправить текст.

        Проверка current_id и запись в PTY выполняются под одним локом,
        чтобы завершение команды не успело подменить адресата."""
        with self._id_lock:
            if self.current_id != exec_id:
                return False
            rec = self.records.get(exec_id)
            if rec is None or rec.state != "NEEDS_INPUT":
                return False
            self.type_text(text, submit=submit)
            return True

    def _watch(self, rec: ExecRecord) -> None:
        t = self.cfg["terminal"]
        tail_n = self.cfg["output"]["tail_lines"]
        deadline = time.monotonic() + t["hard_timeout"]
        try:
            while True:
                time.sleep(0.15)
                piece = self.session.capture.since(self._start_pos)

                rc = find_marker(piece, rec.nonce)
                if rc is not None:
                    rec.exit_code = rc
                    self._finish(rec, "DONE", tail_n)
                    return

                if self._cancel.is_set():
                    self.journal.append({"event": "watch_cancelled",
                                         "exec_id": rec.id,
                                         "capture_len": len(piece or "")})
                    self._finish(rec, "INTERRUPTED", tail_n)
                    return

                if not self.session.is_alive():
                    self._finish(rec, "ERROR", tail_n,
                                extra_note="[bridge] shell-сессия завершилась аварийно во время "
                                           "исполнения этой команды — нужен перезапуск сервера")
                    return

                if time.monotonic() > deadline:
                    # Жёсткий таймаут должен не просто бросить наблюдение:
                    # прерываем команду Ctrl+C и через 2 секунды добиваем
                    # оставшиеся дочерние процессы (если сессия жива).
                    try:
                        self.session.write("\x03")
                        self.journal.append({"event": "ctrl_c",
                                             "exec_id": rec.id,
                                             "reason": "hard_timeout"})
                    except Exception as e:
                        print(f"[bridge] hard_timeout ctrl_c: {e!r}")
                    threading.Timer(2.0, self._kill_children).start()
                    self._finish(rec, "TIMEOUT", tail_n)
                    return

                now = time.monotonic()
                if now - rec._last_tail_at >= 1.0:
                    try:
                        lines = clean_output(piece, rec.command, rec.nonce)
                        if lines:
                            rec.output_tail = self.output_mask_fn(
                                mask_markers("\n".join(lines[-tail_n:])),
                                rec.used_aliases)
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
                                "kind": guess.kind, "line": self.output_mask_fn(guess.line, rec.used_aliases),
                            })
                    elif rec.state == "NEEDS_INPUT":
                        rec.state = "RUNNING"
        finally:
            with self._id_lock:
                if self.current_id == rec.id:
                    self.current_id = None

    def _finish(self, rec: ExecRecord, state: str, tail_n: int, extra_note: str | None = None) -> None:
        lines = clean_output(self.session.capture.since(self._start_pos),
                             rec.command, rec.nonce)
        if extra_note:
            lines = lines + [extra_note]
        rec.state = state
        rec.finished = time.time()
        rec.output_tail = self.output_mask_fn(mask_markers("\n".join(lines[-tail_n:])),
                                       rec.used_aliases)

        if state == "INTERRUPTED" and not rec.output_tail:
            self.journal.append({"event": "interrupted_empty",
                                 "exec_id": rec.id,
                                 "capture_len": len(self.session.capture.since(self._start_pos))})

        self.journal.append({
            "event": "exec_end", "exec_id": rec.id, "state": state,
            "exit_code": rec.exit_code,
            "output_tail": rec.output_tail,
        })

        if self.on_finish is not None:
            try:
                self.on_finish(rec)
            except Exception as e:
                print(f"[bridge] on_finish({rec.id}): {e!r}")