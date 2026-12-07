"""Offline mode refuses network-dependent features without altering normal Host."""

import httpx
from fastapi.testclient import TestClient

from fireblade.web import server, tracking, updates


def test_offline_mode_never_calls_update_or_rewrite(monkeypatch, tmp_path):
    monkeypatch.setenv("FIREBLADE_OFFLINE", "1")
    monkeypatch.setenv("FIREBLADE_UPDATE_CHECK", "on")
    monkeypatch.setenv("FIREBLADE_REWRITE_URL", "https://example.invalid/rewrite")
    monkeypatch.setenv("FIREBLADE_REWRITE_MODEL", "test")

    def forbidden(*args, **kwargs):
        raise AssertionError("an external request was attempted")

    monkeypatch.setattr(updates.Checker, "_fetch", forbidden)
    monkeypatch.setattr(httpx, "post", forbidden)

    with TestClient(server.create_app(tmp_path, "0.16.3")) as client:
        health = client.get("/health").json()
        assert health["offline"] is True
        assert health["update"]["disabled"] is True
        version = client.get("/api/version").json()
        assert version["disabled"] and not version["available"] and not version["command"]
        case = client.post("/api/cases", json={"name": "Offline"}).json()["id"]
        path = f"/api/cases/{case}/tracking/rewrite"
        assert client.get(path).json() == {"enabled": False}
        assert client.post(path, json={"description": "Evidence"}).status_code == 400
        assert client.get("/api/docs").status_code == 404
        assert client.get("/redoc").status_code == 404
        assert client.get("/api/openapi.json").is_success
        csp = client.get("/").headers["content-security-policy"]
        assert "connect-src 'self'" in csp and "default-src 'self'" in csp
        assert client.get("/static/app.js").is_success


def test_online_defaults_remain_unchanged(monkeypatch, tmp_path):
    monkeypatch.delenv("FIREBLADE_OFFLINE", raising=False)
    monkeypatch.delenv("FIREBLADE_UPDATE_CHECK", raising=False)
    monkeypatch.setenv("FIREBLADE_REWRITE_URL", "https://example.invalid/rewrite")
    monkeypatch.setenv("FIREBLADE_REWRITE_MODEL", "test")
    assert tracking.rewrite_configured()
    assert not updates.disabled()
    with TestClient(server.create_app(tmp_path)) as client:
        assert client.get("/health").json()["offline"] is False
        assert client.get("/api/docs").is_success
        assert client.get("/redoc").is_success
        assert "connect-src" not in client.get("/").headers["content-security-policy"]
