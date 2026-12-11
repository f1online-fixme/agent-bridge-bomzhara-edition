"""/api/boot: выдача токена панели и расширению.

Chromium для same-origin GET fetch не отправляет Origin, поэтому панель
идентифицируется по Sec-Fetch-Site/Referer. Чужие origin по-прежнему
получают 403.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from server import main as main_mod
from server.main import app
from server.runtime import ctx

BASE = "http://127.0.0.1:8765"
TOKEN = "test-token"
EXT_ID = "hbbmmgjihcejghmceagkdbdmfnaaaoie"
EXT_ID_OLD = "acdmidelodaanidigmmonfljekcjibmc"


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(ctx, "cfg", {
        "auth": {"token": TOKEN, "extension_id": EXT_ID},
    })
    return TestClient(app, base_url=BASE)


def test_boot_same_origin_fetch_without_origin(client):
    r = client.get("/api/boot", headers={
        "sec-fetch-site": "same-origin",
        "referer": BASE + "/",
    })
    assert r.status_code == 200, r.text
    assert r.json() == {"token": TOKEN}


def test_boot_same_origin_with_origin(client):
    r = client.get("/api/boot", headers={"origin": BASE})
    assert r.status_code == 200, r.text
    assert r.json() == {"token": TOKEN}


def test_boot_extension_origin(client):
    r = client.get("/api/boot", headers={
        "origin": f"chrome-extension://{EXT_ID}",
    })
    assert r.status_code == 200, r.text
    assert r.json() == {"token": TOKEN}


def test_boot_referer_fallback_without_sec_fetch(client):
    r = client.get("/api/boot", headers={"referer": BASE + "/index.html"})
    assert r.status_code == 200, r.text


def test_boot_extension_id_header(client):
    """Service worker Chrome может прислать запрос без Origin/Referer."""
    r = client.get("/api/boot", headers={"x-bridge-extension-id": EXT_ID})
    assert r.status_code == 200, r.text
    assert r.json() == {"token": TOKEN}


def test_boot_rejects_wrong_extension_id_header(client):
    r = client.get("/api/boot", headers={"x-bridge-extension-id": "someone-else"})
    assert r.status_code == 403


def test_boot_accepts_extension_id_list(monkeypatch):
    """ID распакованного расширения зависит от пути, поэтому их может быть два."""
    monkeypatch.setattr(ctx, "cfg", {
        "auth": {"token": TOKEN, "extension_id": [EXT_ID, EXT_ID_OLD]},
    })
    client = TestClient(app, base_url=BASE)

    r = client.get("/api/boot", headers={"x-bridge-extension-id": EXT_ID_OLD})
    assert r.status_code == 200, r.text
    assert r.json() == {"token": TOKEN}

    r = client.get("/api/boot", headers={
        "origin": f"chrome-extension://{EXT_ID}",
    })
    assert r.status_code == 200, r.text

    r = client.get("/api/boot", headers={"x-bridge-extension-id": "someone-else"})
    assert r.status_code == 403


def test_require_extension_accepts_any_id_from_list(monkeypatch):
    monkeypatch.setattr(ctx, "cfg", {
        "auth": {"token": TOKEN, "extension_id": [EXT_ID, EXT_ID_OLD]},
    })

    class _Request:
        headers = {"x-bridge-extension-id": EXT_ID_OLD}

    main_mod._require_extension(_Request())

    class _Foreign:
        headers = {"x-bridge-extension-id": "someone-else"}

    with pytest.raises(Exception) as exc:
        main_mod._require_extension(_Foreign())
    assert getattr(exc.value, "status_code", None) == 403


def test_boot_does_not_trust_bare_sec_fetch_none(client):
    r = client.get("/api/boot", headers={"sec-fetch-site": "none"})
    assert r.status_code == 403


def test_boot_rejects_cross_site_fetch(client):
    r = client.get("/api/boot", headers={
        "sec-fetch-site": "cross-site",
        "referer": "http://evil.example/",
    })
    assert r.status_code == 403


def test_boot_rejects_foreign_origin(client):
    r = client.get("/api/boot", headers={"origin": "http://evil.example"})
    assert r.status_code == 403


def test_boot_rejects_bare_request(client):
    r = client.get("/api/boot")
    assert r.status_code == 403
