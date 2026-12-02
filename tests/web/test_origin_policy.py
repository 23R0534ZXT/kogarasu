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
