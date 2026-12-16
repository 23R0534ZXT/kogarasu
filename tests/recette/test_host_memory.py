import hashlib
import io
import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from fireblade.web.server import create_app
from scripts.recette import host_memory

CAPTURE = b"synthetic capture"
ISF = b'{"metadata": {"format": "6.2.0"}}'
CSV = b"PID,PPID,Process,Offset\n4,0,System,0x10\n8,4,explorer.exe,0x20\n"
PLUGIN = "volatility3.plugins.windows.pslist.PsList"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


class InProcessHost(host_memory.Host):
    def __init__(self, client):
        super().__init__("http://127.0.0.1:8080", timeout=4)
        self.client = client
        self.lost_chunk_reply = False
        self.chunk_lengths = []

    def request(self, method, path, *, expected=200, body=None, binary=None, size=None, timeout=None):
        headers = {"Content-Type": "application/octet-stream"} if binary is not None else {}
        content = binary.read() if hasattr(binary, "read") else binary
        if size is not None:
            assert len(content) == size
        response = self.client.request(method, path, json=body, content=content, headers=headers)
        assert response.status_code == expected, response.text
        if method == "PUT":
            self.chunk_lengths.append(len(content))
            if not self.lost_chunk_reply:
                self.lost_chunk_reply = True
                raise OSError("simulated connection loss after the Host committed the chunk")
        return response.content


def test_recipe_uses_real_host_routes_with_a_fake_worker(tmp_path, monkeypatch):
    worker = tmp_path / "worker.py"
    worker.write_text(f"""
import hashlib
import json
import sys
from pathlib import Path

if sys.argv[1] == 'catalog':
    print(json.dumps([{{'id': {PLUGIN!r}, 'category': 'Processes', 'parameters': {{}}}}]))
    raise SystemExit(0)

request, output = Path(sys.argv[3]), Path(sys.argv[5])
plan = json.loads(request.read_text())
assert Path(plan['source_path']).read_bytes() == {CAPTURE!r}
[symbol] = Path(plan['symbol_paths'][0]).glob('windows/*')
assert symbol.read_bytes() == {ISF!r}
assert plan['plugins'] == [{{'id': {PLUGIN!r}, 'parameters': {{}}}}]
csv = {CSV!r}
(output / 'pslist.csv').write_bytes(csv)
(output / 'manifest.json').write_text(json.dumps({{'version': 1, 'files': [], 'results': [{{
    'plugin_id': {PLUGIN!r}, 'title': 'PsList', 'status': 'complete', 'file': 'pslist.csv',
    'sha256': hashlib.sha256(csv).hexdigest(), 'row_count': 2,
}}]}}))
""", encoding="utf-8")
    (tmp_path / "capture.raw").write_bytes(CAPTURE)
    (tmp_path / "symbol.json").write_bytes(ISF)
    monkeypatch.setitem(host_memory.FIXTURES, "windows", ("capture.raw", digest(CAPTURE), 2, digest(b"[4,8]")))
    monkeypatch.setitem(host_memory.ORACLES, "windows", ("symbol.json", digest(ISF), digest(CSV), 4))
    monkeypatch.setattr(host_memory, "CHUNK_BYTES", 5)
    args = SimpleNamespace(family="windows", fixtures=tmp_path, symbol=None, symbol_sha256=None,
                           case_id=None, analysis_timeout=12)
    report = {}
    with TestClient(create_app(tmp_path / "cases", memory_worker=[sys.executable, str(worker)])) as client:
        host = InProcessHost(client)
        host_memory.qualify(host, args, report)
    assert host.lost_chunk_reply and host.chunk_lengths == [5, 5, 5, len(CAPTURE) - 15]
    assert report["case_created"] is True and report["mode"] == "direct"
    assert report["stage"] == "complete" and report["run_status"] == "complete"
    assert report["capture"]["sha256"] == digest(CAPTURE) and report["symbol"]["sha256"] == digest(ISF)
    assert report["result"]["rows"] == 2 and report["result"]["csv_sha256"] == digest(CSV)
    assert report["result"]["grid_verified"] and report["result"]["explore_pivot_pid"] == 4
    assert "explorer.exe" not in json.dumps(report)


def test_transport_keeps_the_driver_prefix_and_streams_the_isf(monkeypatch):
    connection = MagicMock()
    response = connection.getresponse.return_value
    response.status = 201
    response.read.return_value = b'{"id":"symbol"}'
    constructor = MagicMock(return_value=connection)
    monkeypatch.setattr(host_memory.http.client, "HTTPSConnection", constructor)
    host = host_memory.Host("https://localhost:8080/case/abc123/", 10)
    stream = io.BytesIO(ISF)
    assert host.driver_case == "abc123"
    assert host.json("POST", "/api/example", expected=201, binary=stream, size=len(ISF)) == {"id": "symbol"}
    constructor.assert_called_once_with("localhost", 8080, timeout=10)
    connection.request.assert_called_once_with(
        "POST", "/case/abc123/api/example", body=stream,
        headers={"Content-Type": "application/octet-stream", "Content-Length": str(len(ISF))},
    )
    connection.close.assert_called_once()


def test_unverified_capture_sends_no_request(tmp_path):
    host = MagicMock()
    path = tmp_path / host_memory.FIXTURES["linux"][0]
    path.write_bytes(b"different capture")
    args = SimpleNamespace(family="linux", fixtures=tmp_path, symbol=None, symbol_sha256=None)
    with pytest.raises(host_memory.CheckFailed, match="Local capture SHA-256"):
        host_memory.qualify(host, args, {})
    host.json.assert_not_called()
