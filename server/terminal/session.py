"""ConPTY-сессия: spawn shell, фоновое чтение, capture потока, готовность.

Спавн БЕЗ аргументов (семантика argv pywinpty нестабильна), инициализация —
инъекцией init-строки с ретраями. Готовность и вся логика — по потоку
(OutputCapture); экран pyte — только для /api/screen и xterm.js.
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
        self.proc = PtyProcess.spawn(
            shell_path,
            cwd=os.path.expanduser(cwd) if cwd else None,
            dimensions=(rows, cols),
        )
        self.view = ScreenView(cols, rows)
        self.capture = OutputCapture()
        self.raw = OutputCapture(strip=False)   # сырой VT-поток для xterm.js (SSE)        
        self.ready = threading.Event()
        self._alive = True
        self._lock = threading.Lock()
        self._ready_scan_pos = 0            # ← ДОБАВЛЕНО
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
                    tail = self.capture.since(self._ready_scan_pos)
                    self._ready_scan_pos = len(self.capture)
                    if READY_MARKER in tail:
                        self.ready.set()
        except Exception as e:
            print(f"[bridge] READER УПАЛ: {e!r}")
            import traceback
            traceback.print_exc()
        finally:
            self._alive = False

    def write(self, s: str) -> None:
        # ConPTY: Enter — это CR. Нормализуем любые концы строк в \r\n.
        s = s.replace("\r\n", "\n").replace("\r", "\n")
        self.proc.write(s.replace("\n", "\r\n"))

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
        """Экран (для глаз). Логике — capture.since(pos)."""
        return self.view.text()

    def tail_lines(self, n: int = 25) -> list[str]:
        lines = [ln.rstrip() for ln in self.text().split("\n")]
        return [ln for ln in lines if ln.strip()][-n:]

    def quiet_seconds(self) -> float:
        """Тишина по ВИДИМОМУ тексту потока (ANSI-мусор тишину не сбрасывает)."""
        return time.monotonic() - self.capture.last_visible_mono

    def is_alive(self) -> bool:
        return self._alive and self.proc.isalive()

    def close(self) -> None:
        self._alive = False
        try:
            self.proc.terminate(force=True)
        except Exception:
            pass