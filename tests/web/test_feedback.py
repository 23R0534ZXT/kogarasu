"""Explicit, bounded feedback forwarding; the receiver is the only substituted I/O."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from fastapi.testclient import TestClient

from fireblade.web import feedback
from fireblade.web.server import create_app

ASYNC_CLIENT = httpx.AsyncClient
RECEIVER = "https://collector.example.test"


@pytest.fixture
def client_factory(tmp_path, monkeypatch):
    monkeypatch.setenv("FIREBLADE_UPDATE_CHECK", "off")
    monkeypatch.setenv("FIREBLADE_FEEDBACK_URL", RECEIVER)
    monkeypatch.delenv("FIREBLADE_OFFLINE", raising=False)
    return lambda: TestClient(create_app(tmp_path, "0.18.1"))


def payload(**changes):
    return {
        "submission_id": "a" * 32,
        "kind": "suggestion",
        "message": "Un filtre supplémentaire, s’il vous plaît 🐦",
        "contact": "",
        **changes,
    }


def transport(monkeypatch, handler=None):
    seen = []

    def receive(request):
        seen.append(request)
        if handler:
            return handler(request)
        if request.method == "GET":
            return httpx.Response(200, json={"challenge": "c" * 32, "expires_in": 600})
        return httpx.Response(201, json={"id": "b" * 32, "received": True})

    def factory(*args, **kwargs):
        assert kwargs["trust_env"] is True
        assert kwargs["follow_redirects"] is False
        return ASYNC_CLIENT(*args, **kwargs, transport=httpx.MockTransport(receive))

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    return seen


def test_status_is_local_and_never_opens_a_transport(client_factory, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("status must not contact the collector")

    monkeypatch.setattr(httpx, "AsyncClient", forbidden)
    with client_factory() as client:
        response = client.get("/api/feedback/status")
    assert response.status_code == 200
    assert response.json() == {"available": True, "offline": False, "configured": True}


def test_forwarding_contains_only_the_explicit_fields_and_server_version(
    client_factory, monkeypatch
):
    seen = transport(monkeypatch)
    with client_factory() as client:
        client.post("/api/cases", json={"name": "Private investigation must not travel"})
        response = client.post("/api/feedback", json=payload())
    assert response.status_code == 201
    assert response.json() == {"id": "b" * 32, "received": True}
    assert [str(request.url) for request in seen] == [
        RECEIVER + "/api/feedback/challenge",
        RECEIVER + "/api/feedback",
    ]
    assert json.loads(seen[1].content) == {
        **payload(),
        "version": "0.18.1",
        "challenge": "c" * 32,
    }
    assert all(
        "cookie" not in request.headers and "referer" not in request.headers for request in seen
    )
    assert b"Private investigation" not in seen[1].content


@pytest.mark.parametrize(
    "changes",
    [
        {"message": " \n "},
        {"message": "x" * 10001},
        {"message": 8},
        {"kind": "other"},
        {"submission_id": "not-an-id"},
        {"contact": "x\ny@example.test"},
        {"contact": "x" * 255},
        {"case_path": "/private/evidence.csv"},
    ],
)
def test_invalid_input_never_leaves_the_host(client_factory, monkeypatch, changes):
    seen = transport(monkeypatch)
    with client_factory() as client:
        response = client.post("/api/feedback", json=payload(**changes))
    assert response.status_code == 400
    assert not seen


def test_utf8_character_and_byte_limits_are_consistent(client_factory, monkeypatch):
    seen = transport(monkeypatch)
    with client_factory() as client:
        response = client.post("/api/feedback", json=payload(message="🐦" * 10000))
        excessive = client.post(
            "/api/feedback", content=b"x" * 49153, headers={"Content-Type": "application/json"}
        )
    assert response.status_code == 201
    assert len(seen[1].content) <= 49152
    assert excessive.status_code == 413
    assert len(seen) == 2


def test_escaped_ill_formed_unicode_is_rejected_before_forwarding(client_factory, monkeypatch):
    seen = transport(monkeypatch)
    with client_factory() as client:
        response = client.post(
            "/api/feedback",
            content=json.dumps(payload(message="\ud800"), ensure_ascii=True),
            headers={"Content-Type": "application/json"},
        )
    assert response.status_code == 400
    assert not seen


def test_offline_refusal_precedes_transport_creation(client_factory, monkeypatch):
    monkeypatch.setenv("FIREBLADE_OFFLINE", "1")

    def forbidden(*args, **kwargs):
        pytest.fail("offline feedback attempted network access")

    monkeypatch.setattr(httpx, "AsyncClient", forbidden)
    with client_factory() as client:
        status = client.get("/api/feedback/status")
        response = client.post("/api/feedback", json=payload())
    assert status.json() == {"available": False, "offline": True, "configured": True}
    assert response.status_code == 409


@pytest.mark.parametrize(
    "receiver",
    [
        "",
        "http://example.test",
        "https://user:secret@example.test",
        "https://example.test/?token=secret",
        "https://example.test/#secret",
    ],
)
def test_invalid_or_disabled_receivers_fail_closed(client_factory, monkeypatch, receiver):
    monkeypatch.setenv("FIREBLADE_FEEDBACK_URL", receiver)
    seen = transport(monkeypatch)
    with client_factory() as client:
        status = client.get("/api/feedback/status")
        response = client.post("/api/feedback", json=payload())
    assert status.json() == {"available": False, "offline": False, "configured": False}
    assert response.status_code == 503
    assert "secret" not in response.text
    assert not seen


def test_redirects_are_not_followed(client_factory, monkeypatch):
    seen = transport(
        monkeypatch,
        lambda request: httpx.Response(
            302, headers={"Location": "https://unexpected.example.test"}
        ),
    )
    with client_factory() as client:
        response = client.post("/api/feedback", json=payload())
    assert response.status_code == 503
    assert len(seen) == 1


def test_timeout_is_uncertain_and_never_automatically_replayed(client_factory, monkeypatch):
    def timeout(request):
        raise httpx.ReadTimeout("private transport detail", request=request)

    seen = transport(monkeypatch, timeout)
    with client_factory() as client:
        response = client.post("/api/feedback", json=payload())
    assert response.status_code == 504
    assert "private transport detail" not in response.text
    assert len(seen) == 1


def test_explicit_retry_keeps_id_and_uses_a_fresh_challenge(client_factory, monkeypatch):
    challenges = 0

    def reply(request):
        nonlocal challenges
        if request.method == "GET":
            challenges += 1
            return httpx.Response(200, json={"challenge": str(challenges) * 32, "expires_in": 600})
        return httpx.Response(200, json={"id": "b" * 32, "received": True})

    seen = transport(monkeypatch, reply)
    with client_factory() as client:
        one = client.post("/api/feedback", json=payload())
        two = client.post("/api/feedback", json=payload())
    assert one.status_code == two.status_code == 200
    a, b = [json.loads(request.content) for request in seen if request.method == "POST"]
    assert a["submission_id"] == b["submission_id"] == "a" * 32
    assert a["challenge"] != b["challenge"]


def test_a_success_status_without_a_valid_receipt_is_not_success(client_factory, monkeypatch):
    seen = transport(monkeypatch, lambda request: httpx.Response(200, json={"ok": True}))
    with client_factory() as client:
        response = client.post("/api/feedback", json=payload())
    assert response.status_code == 503
    assert len(seen) == 1


def test_oversized_receiver_responses_are_bounded(client_factory, monkeypatch):
    seen = transport(monkeypatch, lambda request: httpx.Response(200, content=b"x" * 4097))
    with client_factory() as client:
        response = client.post("/api/feedback", json=payload())
    assert response.status_code == 503
    assert len(seen) == 1


def test_receiver_quota_is_reported_without_hiding_retry_timing(client_factory, monkeypatch):
    transport(monkeypatch, lambda request: httpx.Response(429, headers={"Retry-After": "60"}))
    with client_factory() as client:
        response = client.post("/api/feedback", json=payload())
    assert response.status_code == 429
    assert response.headers["retry-after"] == "60"


def test_cross_origin_browser_writes_do_not_reach_the_collector(client_factory, monkeypatch):
    seen = transport(monkeypatch)
    with client_factory() as client:
        response = client.post(
            "/api/feedback", json=payload(), headers={"Origin": "https://unrelated.example.test"}
        )
    assert response.status_code == 403
    assert not seen


def test_explicit_delivery_honors_the_configured_https_proxy(client_factory, monkeypatch):
    received = []

    class Proxy(BaseHTTPRequestHandler):
        def do_CONNECT(self):
            received.append(self.path)
            self.send_response(502)
            self.end_headers()

        def log_message(self, *args):
            pass

    proxy = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    thread.start()
    monkeypatch.delenv("https_proxy", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{proxy.server_port}")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost,testserver")
    try:
        with client_factory() as client:
            response = client.post("/api/feedback", json=payload())
        assert received == ["collector.example.test:443"]
        assert response.status_code == 503
    finally:
        proxy.shutdown()
        proxy.server_close()
        thread.join(timeout=5)


def test_total_delivery_deadline_bounds_a_trickling_response(client_factory, monkeypatch):
    monkeypatch.setattr(feedback, "DELIVERY_TIMEOUT", 0.01, raising=False)

    class SlowResponse(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"{"
            await asyncio.sleep(0.1)
            yield b'"challenge":"' + b"c" * 32 + b'","expires_in":600}'

    seen = transport(
        monkeypatch,
        lambda request: httpx.Response(200, stream=SlowResponse())
        if request.method == "GET"
        else httpx.Response(201, json={"id": "b" * 32, "received": True}),
    )
    with client_factory() as client:
        response = client.post("/api/feedback", json=payload())
    assert response.status_code == 504
    assert len(seen) == 1


def test_streamed_oversize_without_content_length_is_rejected(client_factory, monkeypatch):
    seen = transport(monkeypatch)
    app = client_factory().app

    async def request():
        async def chunks():
            for size in (32000, 16000, 2000):
                yield b"x" * size

        async with ASYNC_CLIENT(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            return await client.post(
                "/api/feedback", content=chunks(), headers={"Content-Type": "application/json"}
            )

    response = asyncio.run(request())
    assert "content-length" not in response.request.headers
    assert response.status_code == 413
    assert not seen
