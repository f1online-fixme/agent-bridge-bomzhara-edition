r"""ConPTY-сессия: spawn shell, фоновое чтение, capture потока, готовность.

v0.4.9: Путь к shell передается в PtyProcess.spawn в виде списка [shell_path].
Это позволяет winpty корректно обрабатывать пути с пробелами (например,
C:\Program Files\PowerShell), не требуя ручного экранирования кавычками.
"""
from __future__ import annotations

import os
import threading
import time

from winpty import PtyProcess

from .vt import OutputCapture, ScreenView

READY_MARKER = "__BRIDGE_READY__"


class TerminalSession:
    def __init__(self, shell_path: str, cwd: str | None = None,
                 cols: int = 110, rows: int = 30):
        self.cols, self.rows = cols, rows
        
        # v0.4.9: передаем список из одного элемента, чтобы winpty сам
        # правильно заэкранировал пробелы через list2cmdline
        self.proc = PtyProcess.spawn(
            [shell_path],
            cwd=os.path.expanduser(cwd) if cwd else None,
            dimensions=(rows, cols),
        )
        self.view = ScreenView(cols, rows)
        self.capture = OutputCapture()
        self.raw = OutputCapture(strip=False)
        self.ready = threading.Event()
        self._alive = True
        self._lock = threading.Lock()
        self._ready_scan_pos = 0
        self._ready_buf = ""
        self._thread = threading.Thread(target=self._reader, daemon=True, name="conpty-reader")
        self._thread.start()

    def _reader(self) -> None:
        try:
            while self._alive and self.proc.isalive():
                try:
                    data = self.proc.read(4096)
                except (EOFError, OSError):
                    break
                except Exception as e:
                    print(f"[bridge] reader: {e!r}")
                    time.sleep(0.2)
                    continue
                if not data:
                    time.sleep(0.01)
                    continue
                with self._lock:
                    self.capture.feed(data)
                    self.raw.feed(data)
                    self.view.feed(data)
                if not self.ready.is_set():
                    tail = self._ready_buf + self.capture.since(
                        self._ready_scan_pos)
                    self._ready_scan_pos = len(self.capture)
                    if READY_MARKER in tail:
                        self.ready.set()
                    else:
                        # маркер может быть разрезан границей чанков —
                        # храним хвост длиной len(marker)-1
                        self._ready_buf = tail[-(len(READY_MARKER) - 1):]
        except Exception as e:
            print(f"[bridge] READER УПАЛ: {e!r}")
            import traceback
            traceback.print_exc()
        finally:
            self._alive = False

    def write(self, s: str) -> None:
        s = s.replace("\r\n", "\n").replace("\r", "\n")
        self.proc.write(s.replace("\n", "\r\n"))

    def resize(self, rows: int, cols: int, *, min_rows: int = 10,
               max_rows: int = 300, min_cols: int = 40,
               max_cols: int = 1000) -> None:
        """Синхронизировать PTY и VT-экран с размером веб-панели.

        xterm.js на клиенте считает cols/rows по фактическому размеру
        #terminal и присылает их сюда. Без setwinsize PowerShell продолжал
        бы переносить строки по старой ширине, и auto-fit был бы только
        визуальным.
        """
        rows = max(min_rows, min(int(rows), max_rows))
        cols = max(min_cols, min(int(cols), max_cols))
        if (rows, cols) == (self.rows, self.cols):
            return
        with self._lock:
            if (rows, cols) == (self.rows, self.cols):
                return
            try:
                self.proc.setwinsize(rows, cols)
            except Exception as e:
                print(f"[bridge] setwinsize({rows}, {cols}) failed: {e!r}")
                return
            self.view.resize(cols, rows)
            self.rows, self.cols = rows, cols

    def wait_ready(self, init_line: str, timeout: float,
                   resend_every: float = 1.5) -> bool:
        deadline = time.monotonic() + timeout
        next_send = 0.0
        while time.monotonic() < deadline:
            if self.ready.is_set():
                return True
            if time.monotonic() >= next_send:
                self.write(init_line + "\n")
                next_send = time.monotonic() + resend_every
            time.sleep(0.05)
        return self.ready.is_set()

    def text(self) -> str:
        return self.view.text()

    def tail_lines(self, n: int = 25) -> list[str]:
        lines = [ln.rstrip() for ln in self.text().split("\n")]
        return [ln for ln in lines if ln.strip()][-n:]

    def quiet_seconds(self) -> float:
        return time.monotonic() - self.capture.last_visible_mono

    def is_alive(self) -> bool:
        return self._alive and self.proc.isalive()

    def close(self) -> None:
        self._alive = False
        try:
            self.proc.terminate(force=True)
        except Exception:
            pass