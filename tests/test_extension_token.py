"""Регрессии авто-токена в расширении.

Popup и service worker обязаны:
- не использовать заглушку dev-token-1;
- запрашивать /api/boot и передавать ID расширения явным заголовком
  (Chrome может не прислать Origin из service worker).
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "extension"


def _read(name: str) -> str:
    return (EXT / name).read_text(encoding="utf-8")


def test_popup_has_no_dev_token_fallback():
    text = _read("popup.js")
    assert "dev-token-1" not in text
    assert "/api/boot" in text
    assert "X-Bridge-Extension-Id" in text


def test_background_boot_uses_extension_id_header():
    text = _read("background.js")
    assert "/api/boot" in text
    assert "X-Bridge-Extension-Id" in text


def test_popup_retries_health_after_403():
    text = _read("popup.js")
    assert "r.status === 403" in text
    assert "bootToken()" in text
