"""Экран (pyte) — для глаз. Поток (OutputCapture) — истина для логики.

OutputCapture — append-only лог декодированного текста сырого потока ConPTY.
len() монотонно растёт, since(pos) возвращает всё после позиции (позиции
переживают обрезку хвоста через абсолютную нумерацию). Часы тишины —
по ВИДИМОМУ тексту: ANSI-мусор тишину не сбрасывает.
"""
from __future__ import annotations

import codecs
import re
import threading
import time
from collections import deque

import pyte

# CSI + OSC + прочие ESC-пары + C0-мусор (кроме \t \n \r)
ANSI_RE = re.compile(
    r"\x1b\[[0-9;?]*[ -/]*[@-~]"            # CSI ... финальный байт
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"   # OSC ... BEL/ST
    r"|\x1b\([0-9A-Za-z]"                   # charset designation ESC ( B
    r"|\x1b[=>]"                             # keypad mode ESC = / ESC >
    r"|\x1b[@-Z\\-_]"                        # прочие двухсимвольные ESC
    r"|[\x00-\x08\x0b\x0c\x0e-\x1a\x7f]"     # C0, исключая 09 0a 0d
)


def strip_ansi(s: str) -> str:
    return ANSI_RE.sub("", s)


class OutputCapture:
    def __init__(self, max_chars: int = 1_000_000, strip: bool = True):
        self._dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._chunks: deque[str] = deque()
        self._dropped = 0
        self._kept = 0
        self._max = max_chars
        self._strip = strip
        self._lock = threading.Lock()
        # watcher/SSE могут многократно запрашивать один и тот же диапазон
        # (например, since(0) для полного экрана) — не пересобираем 1 МБ
        # и не прогоняем ANSI-regex заново, пока буфер не изменился.
        self._since_key: tuple[int, int] | None = None
        self._since_text = ""
        self.last_visible_mono: float = time.monotonic()

    def feed(self, data) -> None:
        s = self._dec.decode(data) if isinstance(data, (bytes, bytearray)) else data
        if not s:
            return
        with self._lock:
            self._chunks.append(s)
            self._kept += len(s)
            self._prune()
            if strip_ansi(s).strip():
                self.last_visible_mono = time.monotonic()

    def _prune(self) -> None:
        while self._kept > self._max and len(self._chunks) > 1:
            c = self._chunks.popleft()
            self._kept -= len(c)
            self._dropped += len(c)

    def __len__(self) -> int:
        with self._lock:
            return self._dropped + self._kept

    def since(self, pos: int) -> str:
        s, _ = self.since_pair(pos)
        return s

    def since_pair(self, pos: int) -> tuple[str, int]:
        """(текст после pos, новый абсолютный конец) — АТОМАРНО.
        Пара устраняет гонку len()/since(): между ними reader мог дописать
        данные, и хвост уходил в SSE повторно (дубль посреди VT-последовательности
        = parsing errors xterm.js)."""
        with self._lock:
            pos = max(pos, self._dropped)
            end = self._dropped + self._kept
            if pos >= end:
                return "", end
            key = (pos, end)
            if self._since_key == key:
                return self._since_text, end
            s = "".join(self._chunks)[pos - self._dropped:]
            out = strip_ansi(s) if self._strip else s
            self._since_key, self._since_text = key, out
            return out, end


class ScreenView:
    """VT-экран для /api/screen и будущего xterm.js. Логике не нужен."""

    def __init__(self, cols: int, rows: int):
        self.screen = pyte.Screen(cols, rows)
        self.stream = pyte.Stream(self.screen)
        self._dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._lock = threading.Lock()
        self._feed_errors = 0

    def feed(self, data) -> None:
        with self._lock:
            if isinstance(data, bytes):
                data = self._dec.decode(data)
            try:
                self.stream.feed(data)
            except Exception as e:
                # pyte падает на части невалидных CSI-последовательностей.
                # Экран — косметика, логика читает OutputCapture; сбой
                # парсера не должен убивать reader всего терминала.
                self._feed_errors += 1
                if self._feed_errors == 1:
                    print(f"[bridge] ScreenView.feed: {e!r} — сброс VT-экрана")
                self.stream = pyte.Stream(self.screen)

    def resize(self, cols: int, rows: int) -> None:
        """Подогнать VT-экран под размер PTY (панель auto-fit)."""
        with self._lock:
            if self.screen.columns == cols and self.screen.lines == rows:
                return
            self.screen.resize(lines=rows, columns=cols)

    def text(self) -> str:
        with self._lock:
            return "\n".join(self.screen.display)