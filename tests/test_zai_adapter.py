"""Регрессия Z.ai: не отправлять команду во время генерации.

В v18.x из content.js пропал признак «модель ещё печатает». Из-за этого
пауза стрима длиннее stableTicks принималась за завершение, и в мост
уходила обрезанная команда. Признак Z.ai — кнопка Stop в композере
(`div[aria-label="Stop"]`); после генерации она сменяется на Send.
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTENT_JS = ROOT / "extension" / "content.js"
ADAPTERS_JSON = ROOT / "config" / "adapters.json"


def test_zai_config_has_stop_generating_selectors():
    adapters = json.loads(ADAPTERS_JSON.read_text(encoding="utf-8"))
    generating = adapters["chat.z.ai"].get("generating")

    assert generating, "config/adapters.json: у chat.z.ai нет generating"
    assert 'div[aria-label="Stop"]' in generating
    assert "button.rounded-full span.size-3.rounded-xs" in generating


def test_content_js_has_default_zai_generating_selectors():
    src = CONTENT_JS.read_text(encoding="utf-8")
    start = src.index('"chat.z.ai": {')
    end = src.index('"chatgpt.com": {', start)
    zai = src[start:end]

    assert "generating:" in zai
    assert 'div[aria-label=\\"Stop\\"]' in zai
    assert "span.size-3.rounded-xs" in zai


def test_default_adapter_is_built_not_raw_config():
    """ADAPTER должен быть объектом с методами, а не сырым cfg-объектом.

    После перехода на config-схему адаптеров инициализация осталась
    `DEFAULT_ADAPTERS[HOST]`, поэтому до ответа сервера polling-цикл
    падал на `ADAPTER.lastMsg is not a function`.
    """
    src = CONTENT_JS.read_text(encoding="utf-8")
    assert "let ADAPTER = buildAdapter(DEFAULT_ADAPTERS[HOST]);" in src


def test_polling_waits_for_generation_end_before_dispatch():
    src = CONTENT_JS.read_text(encoding="utf-8")
    loop = src.index("setInterval(() => {", src.index("let lastHash"))
    body = src.index("const body = blocks[blocks.length - 1].body;", loop)

    gate = src.index("ADAPTER.generating && ADAPTER.generating()", loop)
    assert gate < body, "generation-gate должен стоять до извлечения команды"
    assert "stableSince" in src[loop:body], "нужна временная стабилизация, а не только тики"
    assert "STABLE_MS" in src[:body], "должен быть задан минимальный интервал тишины"


def test_grab_last_refuses_while_generating():
    src = CONTENT_JS.read_text(encoding="utf-8")
    grab = src.index('if (msg.type === "grabLast")')
    msgs = src.index("const msgs = ADAPTER.allMsgs", grab)
    assert "ADAPTER.generating && ADAPTER.generating()" in src[grab:msgs]
