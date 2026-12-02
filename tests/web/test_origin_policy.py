"""The Host and Driver accept same-origin work and keep browser mutations local."""

from fastapi.testclient import TestClient

from fireblade.web import agency, server


def test_host_and_driver_enforce_origin_before_routing(tmp_path):
    apps = [
        server.create_app(tmp_path / "host"),
        agency.create_app(tmp_path / "volumes", tmp_path / "certs"),
    ]
    for app in apps:
        client = TestClient(app)
        url = "/api/cases"
        blocked = client.post(
            url, json={"name": "External"}, headers={"origin": "https://other.invalid"}
        )
        assert blocked.status_code == 403
        assert client.get(url).json()["cases"] == []
        allowed = client.post(url, json={"name": "Local"}, headers={"origin": "http://testserver"})
        assert allowed.status_code < 400, allowed.text
        assert client.get("/health").headers["referrer-policy"] == "no-referrer"


def test_origin_identity_accounts_for_transport_and_effective_ports():
    from fireblade.web.browser_origin import matches_origin

    assert matches_origin("http://Case.Local", "http", "case.local:80")
    assert matches_origin("https://case.local:443", "https", "case.local")
    assert matches_origin("https://[::1]:9443", "https", "[::1]:9443")
    assert not matches_origin("https://case.local", "http", "case.local")
    assert not matches_origin("http://case.local", "https", "case.local")
    assert not matches_origin("https://case.local:9443", "https", "case.local")
    assert not matches_origin("null", "https", "case.local")


def test_host_and_driver_accept_the_effective_https_scheme_from_a_trusted_proxy(tmp_path):
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    apps = [
        server.create_app(tmp_path / "host"),
        agency.create_app(tmp_path / "volumes", tmp_path / "certs"),
    ]
    for app in apps:
        proxied = ProxyHeadersMiddleware(app, trusted_hosts=["127.0.0.1"])
        with TestClient(proxied, base_url="http://case.local", client=("127.0.0.1", 55000)) as http:
            reply = http.post(
                "/api/cases",
                json={"name": "HTTPS workspace"},
                headers={
                    "host": "case.local:443",
                    "origin": "https://case.local",
                    "x-forwarded-proto": "https",
                },
            )
            assert reply.is_success, reply.text
