"""history.jsonl: время запуска, завершения и длительность команд."""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

from server.runtime import History, _history_exec_record
from server.state.runner import ExecRecord, ExecRunner

ROOT = Path(__file__).resolve().parents[1]
APP_JS = ROOT / "server" / "ui" / "static" / "app.js"
STYLE_CSS = ROOT / "server" / "ui" / "static" / "style.css"


def _local(ts: float, fmt: str) -> str:
    return time.strftime(fmt, time.localtime(ts))


def test_add_stores_start_finish_and_duration(tmp_path):
    h = History(tmp_path, capacity=10)
    h.add({"raw": "echo hi", "target": "local", "state": "DONE",
           "exit_code": 0, "tier": "read_only", "exec_id": "cmd_1",
           "started": 1000.0, "finished": 1002.5})

    item = h.view()[0]
    assert item["exec_id"] == "cmd_1"
    assert item["started"] == 1000.0
    assert item["finished"] == 1002.5
    assert item["duration_ms"] == 2500
    # ts/date привязаны к запуску, а не к моменту записи в журнал
    assert item["ts"] == 1000.0
    assert item["date"] == _local(1000.0, "%d.%m.%Y %H:%M")
    assert item["started_at"] == _local(1000.0, "%Y-%m-%d %H:%M:%S")
    assert item["finished_at"] == _local(1002.5, "%Y-%m-%d %H:%M:%S")


def test_history_persists_and_reloads(tmp_path):
    h = History(tmp_path, capacity=10)
    h.add({"raw": "sleep", "state": "DONE", "exit_code": 0,
           "exec_id": "cmd_2", "started": 10.0, "finished": 11.25})
    h2 = History(tmp_path, capacity=10)

    assert h2.view()[0]["duration_ms"] == 1250
    lines = (tmp_path / "history.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["exec_id"] == "cmd_2"


def test_history_exec_record_links_journal_and_timings():
    item = SimpleNamespace(target_name="local", tier="read_only")
    view = {"id": "cmd_4", "state": "DONE", "exit_code": 0,
            "created": 100.0, "finished": 101.5}

    rec = _history_exec_record("@local echo hi", item, view)

    assert rec["exec_id"] == "cmd_4"
    assert rec["started"] == 100.0
    assert rec["finished"] == 101.5
    assert rec["target"] == "local"
    assert rec["tier"] == "read_only"


def test_finish_exec_patches_running_record_in_memory_and_file(tmp_path):
    h = History(tmp_path, capacity=10)
    h.add({"raw": "ping", "state": "RUNNING", "exit_code": None,
           "exec_id": "cmd_3", "started": 1000.0})

    h.finish_exec(SimpleNamespace(id="cmd_3", state="DONE",
                                  exit_code=0, finished=1004.0))

    item = h.view()[0]
    assert item["state"] == "DONE"
    assert item["exit_code"] == 0
    assert item["duration_ms"] == 4000
    assert item["finished_at"]

    saved = json.loads(
        (tmp_path / "history.jsonl").read_text(encoding="utf-8").strip())
    assert saved["state"] == "DONE"
    assert saved["duration_ms"] == 4000


def test_finish_exec_keeps_file_lines_outside_memory_capacity(tmp_path):
    h = History(tmp_path, capacity=1)
    h.add({"raw": "old", "state": "RUNNING",
           "exec_id": "cmd_old", "started": 1.0})
    h.add({"raw": "new", "state": "DONE", "exec_id": "cmd_new",
           "started": 2.0, "finished": 3.0})

    # cmd_old уже вытеснен из памяти — файл всё равно не должен пострадать
    h.finish_exec(SimpleNamespace(id="cmd_old", state="DONE",
                                  exit_code=0, finished=9.0))

    lines = (tmp_path / "history.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["state"] == "RUNNING"


class _Capture:
    def since(self, _pos):
        return ""


class _Session:
    def __init__(self):
        self.capture = _Capture()


class _Journal:
    def __init__(self):
        self.events = []

    def append(self, event):
        self.events.append(event)


def test_runner_notifies_on_finish():
    calls = []
    runner = ExecRunner(_Session(), {}, _Journal())
    runner.on_finish = calls.append

    rec = ExecRecord(id="cmd_5", command="echo hi", nonce="abc")
    runner._finish(rec, "DONE", 30)

    assert calls == [rec]
    assert rec.state == "DONE"
    assert rec.finished is not None


def test_history_panel_requests_300_records():
    src = APP_JS.read_text(encoding="utf-8")
    assert "/api/history?q=" in src
    assert "&limit=300" in src


def test_history_has_horizontal_scroll_for_long_commands():
    css = STYLE_CSS.read_text(encoding="utf-8")
    assert "#history { flex: 1; min-height: 0; overflow: auto;" in css
    assert "#history .hist-inner { width: max-content; min-width: 100%; }" in css

    start = css.index(".recent {")
    recent = css[start:css.index("}", start)]
    assert "white-space:nowrap" in recent
    assert "overflow:hidden" not in recent
    assert "text-overflow:ellipsis" not in recent

    src = APP_JS.read_text(encoding="utf-8")
    assert 'class="hist-inner"' in src
