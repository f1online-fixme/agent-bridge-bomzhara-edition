"""Auto-fit панели: размер xterm.js должен доезжать до реального PTY.

Регрессии:
- ScreenView не менял размер pyte-экрана при resize терминала;
- /api/state отдавал размер из config/app.yaml, а не фактический;
- не было endpoint'а, который применяет размер панели к ConPTY.
"""
from __future__ import annotations

import threading
from pathlib import Path

import pytest
from pydantic import ValidationError

from server.runtime import TermResizeRequest
from server.terminal.session import TerminalSession
from server.terminal.vt import ScreenView

ROOT = Path(__file__).resolve().parents[1]
APP_JS = ROOT / "server" / "ui" / "static" / "app.js"


class FakeProc:
    def __init__(self) -> None:
        self.calls: list[tuple[int, int]] = []

    def setwinsize(self, rows: int, cols: int) -> None:
        self.calls.append((rows, cols))


class FakeView:
    def __init__(self) -> None:
        self.calls: list[tuple[int, int]] = []

    def resize(self, cols: int, rows: int) -> None:
        self.calls.append((cols, rows))


def make_session() -> TerminalSession:
    s = object.__new__(TerminalSession)
    s._lock = threading.Lock()
    s.proc = FakeProc()
    s.view = FakeView()
    s.cols, s.rows = 160, 40
    return s


def test_screen_view_resize_changes_pyte_dimensions():
    view = ScreenView(40, 10)
    view.feed("hello\r\nworld")

    view.resize(60, 12)
    assert view.screen.columns == 60
    assert view.screen.lines == 12
    assert "hello" in view.text()

    view.resize(20, 5)
    assert view.screen.columns == 20
    assert view.screen.lines == 5
    view.feed("\r\nok")
    assert "ok" in view.text()


def test_terminal_session_resize_syncs_pty_and_vt():
    s = make_session()

    s.resize(52, 200)

    assert s.rows == 52 and s.cols == 200
    assert s.proc.calls == [(52, 200)]
    assert s.view.calls == [(200, 52)]


def test_terminal_session_resize_is_idempotent():
    s = make_session()

    s.resize(40, 160)

    assert s.proc.calls == []
    assert s.view.calls == []


def test_terminal_session_resize_clamps_absurd_values():
    s = make_session()

    s.resize(1, 1)
    assert (s.rows, s.cols) == (10, 40)

    s.resize(9999, 9999)
    assert (s.rows, s.cols) == (300, 1000)


def test_term_resize_request_validation():
    req = TermResizeRequest(rows=52, cols=200)
    assert (req.rows, req.cols) == (52, 200)

    with pytest.raises(ValidationError):
        TermResizeRequest(rows=0, cols=200)
    with pytest.raises(ValidationError):
        TermResizeRequest(rows=52, cols=0)
    with pytest.raises(ValidationError):
        TermResizeRequest(rows=9, cols=200)
    with pytest.raises(ValidationError):
        TermResizeRequest(rows=52, cols=39)


def test_resize_endpoint_registered():
    from server.main import app

    paths = {getattr(r, "path", "") for r in app.router.routes}
    assert "/api/term/resize" in paths


def test_state_uses_session_size_not_config():
    src = (ROOT / "server" / "main.py").read_text(encoding="utf-8")
    start = src.index('@app.get("/api/state")')
    end = src.index('@app.post("/api/plan")', start)
    state = src[start:end]

    assert '"term": {"cols": s.cols, "rows": s.rows' in state


def test_frontend_fits_and_syncs_terminal():
    src = APP_JS.read_text(encoding="utf-8")

    assert "function fitTerminal(" in src
    assert '"/api/term/resize"' in src
    assert "ResizeObserver" in src
    assert "viewport.clientWidth" in src
    assert "viewport.clientHeight" in src
