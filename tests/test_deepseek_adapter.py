"""Регрессия DeepSeek: не подхватывать команду во время стрима.

DeepSeek очень быстро печатает, а адаптер не имел generation-gate: пауза
в стриме принималась за завершение, и в мост уходила обрезанная команда.
Признак готовности — кнопка Send (стрелка) в композере; пока её нет,
вместо неё показан Stop/квадрат. После появления Send нужна пауза 2.5 с.
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTENT_JS = ROOT / "extension" / "content.js"
ADAPTERS_JSON = ROOT / "config" / "adapters.json"

SEND_ARROW = "M8.3125 0.980206"


def test_deepseek_config_has_generation_gate():
    adapters = json.loads(ADAPTERS_JSON.read_text(encoding="utf-8"))
    ds = adapters["chat.deepseek.com"]

    generating = ds.get("generating")
    assert generating, "config/adapters.json: у chat.deepseek.com нет generating"
    assert 'div[aria-label="Stop"]' in generating

    done = ds.get("done")
    assert done, "config/adapters.json: у chat.deepseek.com нет done"
    assert any(SEND_ARROW in sel for sel in done), \
        "done-селектор должен ловить стрелку Send из inspect DS button"


def test_content_js_has_default_deepseek_generation_gate():
    src = CONTENT_JS.read_text(encoding="utf-8")
    start = src.index('"chat.deepseek.com": {')
    end = src.index("\n  }\n};", start)
    ds = src[start:end]

    assert "generating:" in ds
    assert 'div[aria-label=\\"Stop\\"]' in ds
    assert "done:" in ds
    assert SEND_ARROW in ds


def test_polling_waits_for_deepseek_done_before_dispatch():
    src = CONTENT_JS.read_text(encoding="utf-8")
    loop = src.index("setInterval(() => {", src.index("let lastHash"))
    body = src.index("const body = blocks[blocks.length - 1].body;", loop)

    gate = src.index("ADAPTER.done && !ADAPTER.done()", loop)
    assert gate < body, "done-gate должен стоять до извлечения команды"
    assert "STABLE_MS" in src[:body]
    assert "stableSince" in src[loop:body]


def test_grab_last_refuses_while_deepseek_not_done():
    src = CONTENT_JS.read_text(encoding="utf-8")
    grab = src.index('if (msg.type === "grabLast")')
    msgs = src.index("const msgs = ADAPTER.allMsgs", grab)
    assert "ADAPTER.done && !ADAPTER.done()" in src[grab:msgs]


def test_adapter_without_done_marker_stays_compatible():
    src = CONTENT_JS.read_text(encoding="utf-8")
    start = src.index("done: () => {")
    end = src.index("input: () => {", start)
    done_fn = src[start:end]

    assert "if (!sels.length) return true;" in done_fn


def test_done_gate_ignores_hidden_send_icon():
    src = CONTENT_JS.read_text(encoding="utf-8")
    start = src.index("done: () => {")
    end = src.index("input: () => {", start)
    done_fn = src[start:end]

    assert "isVisible(el)" in done_fn, \
        "скрытая стрелка Send не должна открывать gate во время генерации"
