"""Automatic memory symbols obey exact image identity and Host network policy."""

import base64
import hashlib
import json
import lzma
import os
import sys

import httpx
import pytest

from fireblade.web import memory_symbols
from fireblade.web.memory_sources import MemorySources

requires_host_storage = pytest.mark.skipif(
    os.name != "posix", reason="Persisted memory symbols use POSIX storage"
)

BANNER = b"Linux version 6.1.0-42-amd64 (debian-kernel@lists.debian.org) #1 SMP\n\x00"
OTHER_BANNER = BANNER.replace(b"#1", b"#2")
CONSOLE_BANNER = BANNER[:-1] + b"MemTotal: 215568 kB\r\nBoot complete\x00"


def linux_hint(banner):
    return {"kind": "linux-banner", "banner_b64": base64.b64encode(banner).decode()}


HINT_LINUX = linux_hint(BANNER)
WIN = {"kind": "windows-pdb", "database": "ntkrnlmp.pdb", "guid": "A" * 32, "age": 1}
ASSET = (
    "https://github.com/Abyss-W4tcher/volatility3-symbols/releases/download/"
    "isf-Debian-amd64/kernel.json.xz"
)


def isf(banner):
    body = {
        "metadata": {"format": "6.2.0"},
        "symbols": {
            "linux_banner": {"address": 0, "constant_data": base64.b64encode(banner).decode()},
        },
    }
    return lzma.compress(json.dumps(body).encode())


def resolver(transport):
    return memory_symbols.MemorySymbolResolver(
        client_factory=lambda: httpx.Client(transport=transport, follow_redirects=False)
    )


def workspace(tmp_path):
    case = tmp_path / "case"
    case.mkdir()
    scratch = tmp_path / "symbol-scratch"
    scratch.mkdir()
    return MemorySources(case), scratch


def ambiguous_linux(*banners):
    return {
        "version": 1,
        "os": "linux",
        "status": "ambiguous",
        "scan_complete": True,
        "hints": [linux_hint(banner) for banner in banners],
    }


@requires_host_storage
def test_complete_ambiguous_linux_probe_resolves_one_usable_exact_index_entry(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("FIREBLADE_OFFLINE", raising=False)
    store, _ = workspace(tmp_path)
    payload = isf(BANNER)
    visited = []

    def fetch(request):
        url = str(request.url)
        visited.append(url)
        if url == memory_symbols.LINUX_INDEX:
            return httpx.Response(
                200,
                json={
                    BANNER[:-2].decode(): [ASSET],
                    OTHER_BANNER[:-2].decode(): ["https://example.test/unapproved.json.xz"],
                },
            )
        assert url == ASSET
        return httpx.Response(200, content=payload)

    probe = ambiguous_linux(CONSOLE_BANNER, OTHER_BANNER, BANNER, BANNER, BANNER[:-1] + b"\n\x00")
    result = resolver(httpx.MockTransport(fetch)).resolve_ambiguous_linux(probe, store)
    assert result["sha256"] == hashlib.sha256(payload).hexdigest()
    assert store.symbol_path(result["id"]).read_bytes() == payload
    assert visited == [memory_symbols.LINUX_INDEX, ASSET]


@pytest.mark.parametrize(
    "banners, indexed",
    [
        ((CONSOLE_BANNER, OTHER_BANNER), (BANNER,)),
        ((BANNER, OTHER_BANNER), (BANNER, OTHER_BANNER)),
    ],
)
@requires_host_storage
def test_ambiguous_linux_probe_requires_one_indexed_candidate_before_downloading(
    tmp_path, monkeypatch, banners, indexed
):
    monkeypatch.delenv("FIREBLADE_OFFLINE", raising=False)
    store, _ = workspace(tmp_path)
    visited = []

    def fetch(request):
        url = str(request.url)
        visited.append(url)
        assert url == memory_symbols.LINUX_INDEX
        return httpx.Response(200, json={banner[:-2].decode(): [ASSET] for banner in indexed})

    with pytest.raises(memory_symbols.SymbolLookupError, match="exact"):
        resolver(httpx.MockTransport(fetch)).resolve_ambiguous_linux(
            ambiguous_linux(*banners), store
        )
    assert visited == [memory_symbols.LINUX_INDEX]
    assert store.list_symbols() == []


@pytest.mark.parametrize(
    "complete, banners, error",
    [
        (False, (BANNER, OTHER_BANNER), "complete"),
        (None, (BANNER, OTHER_BANNER), "complete"),
        (True, (BANNER,) * 17, "bounded"),
        (True, (BANNER, CONSOLE_BANNER[:-1] + b"X" * 4096 + b"\x00"), "invalid"),
    ],
)
@requires_host_storage
def test_incomplete_or_unbounded_ambiguous_linux_probe_does_not_consult_index(
    tmp_path, monkeypatch, complete, banners, error
):
    monkeypatch.delenv("FIREBLADE_OFFLINE", raising=False)
    store, _ = workspace(tmp_path)

    def no_client():
        pytest.fail("An incomplete or unbounded probe opened a symbol transport")

    probe = ambiguous_linux(*banners) | {"scan_complete": complete}
    with pytest.raises(memory_symbols.SymbolLookupError, match=error):
        memory_symbols.MemorySymbolResolver(client_factory=no_client).resolve_ambiguous_linux(
            probe, store
        )


@requires_host_storage
def test_ambiguous_linux_probe_fails_closed_when_the_downloaded_banner_differs(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("FIREBLADE_OFFLINE", raising=False)
    store, _ = workspace(tmp_path)

    def fetch(request):
        if str(request.url) == memory_symbols.LINUX_INDEX:
            return httpx.Response(200, json={BANNER[:-2].decode(): [ASSET]})
        assert str(request.url) == ASSET
        return httpx.Response(200, content=isf(OTHER_BANNER))

    with pytest.raises(memory_symbols.SymbolLookupError, match="exact"):
        resolver(httpx.MockTransport(fetch)).resolve_ambiguous_linux(
            ambiguous_linux(BANNER, CONSOLE_BANNER), store
        )
    assert store.list_symbols() == []


@requires_host_storage
def test_linux_fetch_validates_exact_banner_before_publishing(tmp_path, monkeypatch):
    monkeypatch.delenv("FIREBLADE_OFFLINE", raising=False)
    store, scratch = workspace(tmp_path)
    payload = isf(BANNER)
    visited = []

    def fetch(request):
        url = str(request.url)
        visited.append(url)
        if url == memory_symbols.LINUX_INDEX:
            return httpx.Response(200, json={BANNER.rstrip(b"\n\0").decode(): [ASSET]})
        assert url == ASSET
        return httpx.Response(200, content=payload)

    result = resolver(httpx.MockTransport(fetch)).resolve([HINT_LINUX], store, scratch)
    assert result["sha256"] == hashlib.sha256(payload).hexdigest()
    assert store.symbol_path(result["id"]).read_bytes() == payload
    assert visited == [memory_symbols.LINUX_INDEX, ASSET]


@requires_host_storage
def test_similar_linux_release_never_publishes_a_different_banner(tmp_path, monkeypatch):
    monkeypatch.delenv("FIREBLADE_OFFLINE", raising=False)
    store, scratch = workspace(tmp_path)

    def fetch(request):
        if str(request.url) == memory_symbols.LINUX_INDEX:
            return httpx.Response(200, json={BANNER.rstrip(b"\n\0").decode(): [ASSET]})
        return httpx.Response(200, content=isf(BANNER.replace(b"#1", b"#2")))

    with pytest.raises(memory_symbols.SymbolLookupError, match="exact"):
        resolver(httpx.MockTransport(fetch)).resolve([HINT_LINUX], store, scratch)
    assert store.list_symbols() == []


@pytest.mark.parametrize("age, symbol_key", [(1, "1"), (26, "1A")])
@requires_host_storage
def test_windows_pdb_uses_an_exact_bounded_microsoft_url(tmp_path, monkeypatch, age, symbol_key):
    monkeypatch.delenv("FIREBLADE_OFFLINE", raising=False)
    store, scratch = workspace(tmp_path)
    pdb = b"Microsoft C/C++ MSF 7.00\r\n\x1aDS\x00\x00\x00fixture"
    windows = WIN | {"age": age}

    def fetch(request):
        assert str(request.url) == (
            "https://msdl.microsoft.com/download/symbols/ntkrnlmp.pdb/"
            + "A" * 32
            + f"{symbol_key}/ntkrnlmp.pdb"
        )
        return httpx.Response(200, content=pdb)

    def convert(source, hint):
        assert source.read_bytes() == pdb
        assert hint == windows
        target = scratch / "converted.json"
        target.write_text(
            json.dumps(
                {
                    "metadata": {
                        "windows": {
                            "pdb": {
                                "GUID": WIN["guid"],
                                "age": age,
                                "database": WIN["database"],
                            }
                        }
                    }
                }
            )
        )
        return target

    result = resolver(httpx.MockTransport(fetch)).resolve(
        [windows], store, scratch, convert_pdb=convert
    )
    assert result["os"] == "windows"
    assert result["name"] == "ntkrnlmp-" + "A" * 32 + f"-{age}.json"


@requires_host_storage
def test_windows_resolves_the_compressed_symbol_when_microsoft_has_no_raw_pdb(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("FIREBLADE_OFFLINE", raising=False)
    store, scratch = workspace(tmp_path)
    versioned = memory_symbols.WINDOWS_BASE + "ntkrnlmp.pdb/" + WIN["guid"] + "1/"
    cabinet = b"MSCF synthetic cabinet"
    pdb = b"Microsoft C/C++ MSF 7.00\r\n\x1aDS\x00\x00\x00fixture"
    visited = []

    def fetch(request):
        visited.append(str(request.url))
        if str(request.url) == versioned + "ntkrnlmp.pdb":
            return httpx.Response(404)
        assert str(request.url) == versioned + "ntkrnlmp.pd_"
        return httpx.Response(200, content=cabinet)

    def unpack(source, destination, _check):
        assert source.read_bytes() == cabinet
        assert destination.name == "ntkrnlmp.pdb"
        destination.write_bytes(pdb)

    def convert(source, hint):
        assert source.read_bytes() == pdb and hint == WIN
        target = scratch / "converted.json"
        target.write_text(
            json.dumps(
                {
                    "metadata": {
                        "windows": {
                            "pdb": {
                                "GUID": WIN["guid"],
                                "age": 1,
                                "database": WIN["database"],
                            }
                        }
                    }
                }
            )
        )
        return target

    monkeypatch.setattr(memory_symbols, "_unpack_windows_pdb", unpack, raising=False)
    result = resolver(httpx.MockTransport(fetch)).resolve(
        [WIN], store, scratch, convert_pdb=convert
    )
    assert result["os"] == "windows"
    assert visited == [versioned + "ntkrnlmp.pdb", versioned + "ntkrnlmp.pd_"]


def test_microsoft_cdn_refusal_is_distinct_from_a_missing_symbol(tmp_path, monkeypatch):
    monkeypatch.delenv("FIREBLADE_OFFLINE", raising=False)
    store, scratch = workspace(tmp_path)
    visited = []

    def fetch(request):
        visited.append(request.url.host)
        if request.url.host == "msdl.microsoft.com":
            return httpx.Response(
                302,
                headers={
                    "Location": "https://vsblobprodexample.blob.core.windows.net/symbols/ntkrnlmp.pdb",
                },
            )
        return httpx.Response(403)

    with pytest.raises(memory_symbols.SymbolLookupError, match=r"refused.*403"):
        resolver(httpx.MockTransport(fetch)).resolve(
            [WIN], store, scratch, convert_pdb=lambda *_: None
        )
    assert visited == ["msdl.microsoft.com", "vsblobprodexample.blob.core.windows.net"]


@pytest.mark.parametrize(
    "redirect",
    [
        "http://msdl.microsoft.com/download/symbols/test",
        "https://example.test/ntkrnlmp.pdb",
        "https://127.0.0.1/ntkrnlmp.pdb",
    ],
)
def test_unapproved_symbol_redirect_is_never_followed(tmp_path, monkeypatch, redirect):
    monkeypatch.delenv("FIREBLADE_OFFLINE", raising=False)
    store, scratch = workspace(tmp_path)
    visited = []

    def fetch(request):
        visited.append(request.url.host)
        return httpx.Response(302, headers={"Location": redirect})

    with pytest.raises(memory_symbols.SymbolLookupError, match="approved"):
        resolver(httpx.MockTransport(fetch)).resolve(
            [WIN], store, scratch, convert_pdb=lambda *_: None
        )
    assert visited == ["msdl.microsoft.com"]


def test_offline_symbol_resolution_never_opens_a_transport(tmp_path, monkeypatch):
    monkeypatch.setenv("FIREBLADE_OFFLINE", "1")
    store, scratch = workspace(tmp_path)

    def no_client():
        pytest.fail("Offline Host tried to start symbol networking")

    with pytest.raises(memory_symbols.SymbolLookupError, match="offline"):
        memory_symbols.MemorySymbolResolver(client_factory=no_client).resolve(
            [HINT_LINUX], store, scratch
        )
    with pytest.raises(memory_symbols.SymbolLookupError, match="offline"):
        memory_symbols.MemorySymbolResolver(client_factory=no_client).resolve_ambiguous_linux(
            ambiguous_linux(BANNER, CONSOLE_BANNER), store
        )


FAKE_WORKER = r"""
import hashlib
import json
import lzma
import sys
from pathlib import Path

if sys.argv[1] == "catalog":
    print(json.dumps([{"id":"linux.pslist.PsList", "title":"Processes", "category":"Processes"}]))
    raise SystemExit(0)

args = dict(zip(sys.argv[2::2], sys.argv[3::2]))
request = json.loads(Path(args["--request"]).read_text())
output = Path(args["--output"])
if sys.argv[1] == "probe":
    metadata = PROBE_FIXTURE
else:
    entry = {"plugin_id":"linux.pslist.PsList", "title":"Processes", "row_count":0}
    tables = [table for path in request["symbol_paths"]
              for table in Path(path, "linux").glob("*.isf.json.xz")]
    preferred = Path(request.get("preferred_symbol", ""))
    if len(tables) == 3 and preferred in tables and b"validated.fixture" in lzma.decompress(
        preferred.read_bytes()
    ):
        data = b"PID,PPID,COMM\n1,0,init\n"
        (output / "processes.csv").write_bytes(data)
        entry.update(status="complete", row_count=1, file="processes.csv",
                     sha256=hashlib.sha256(data).hexdigest())
    else:
        entry.update(status="error", requires_symbols=True, error="Exact Linux symbols required.")
    metadata = {"version":1, "files":[], "results":[entry]}
(output / "manifest.json").write_text(json.dumps(metadata))
"""


@pytest.mark.skipif(sys.platform != "linux", reason="The Host worker targets Linux")
@pytest.mark.parametrize(
    "status, complete",
    [
        ("identified", True),
        ("ambiguous", True),
        ("ambiguous", False),
    ],
)
def test_run_retries_with_a_verified_automatic_symbol(tmp_path, monkeypatch, status, complete):
    from sys import executable
    from time import monotonic, sleep

    from fastapi.testclient import TestClient

    from fireblade.web import memory_jobs
    from fireblade.web.server import create_app

    monkeypatch.delenv("FIREBLADE_OFFLINE", raising=False)
    document = json.loads(lzma.decompress(isf(BANNER)))
    document["metadata"]["source"] = "validated.fixture"
    payload = lzma.compress(json.dumps(document).encode())
    visited = []

    def fetch(request):
        url = str(request.url)
        visited.append(url)
        if url == memory_symbols.LINUX_INDEX:
            return httpx.Response(200, json={BANNER.rstrip(b"\n\0").decode(): [ASSET]})
        assert str(request.url) == ASSET
        return httpx.Response(200, content=payload)

    monkeypatch.setattr(
        memory_jobs,
        "MemorySymbolResolver",
        lambda: resolver(httpx.MockTransport(fetch)),
        raising=False,
    )
    script = tmp_path / "memory_worker.py"
    probe = ambiguous_linux(BANNER, CONSOLE_BANNER) | {"status": status, "scan_complete": complete}
    if status == "identified":
        probe["hints"] = [HINT_LINUX]
    script.write_text(FAKE_WORKER.replace("PROBE_FIXTURE", repr(probe)))
    with TestClient(
        create_app(tmp_path / "cases", memory_worker=[executable, str(script)])
    ) as client:
        case = (
            client.post("/api/cases", json={"name": "Symbol retry"}).raise_for_status().json()["id"]
        )
        prefix = f"/api/cases/{case}/memory"
        for name, banner in (("existing", BANNER), ("other-kernel", BANNER.replace(b"#1", b"#2"))):
            client.post(
                f"{prefix}/symbols",
                params={"name": f"{name}.json.xz", "os": "linux"},
                content=isf(banner),
                headers={"content-type": "application/octet-stream"},
            ).raise_for_status()
        source = (
            client.post(
                f"{prefix}/sources",
                params={"name": "kernel.raw", "os": "linux"},
                content=b"test kernel capture",
                headers={"content-type": "application/octet-stream"},
            )
            .raise_for_status()
            .json()
        )
        response = (
            client.post(
                f"{prefix}/runs",
                json={
                    "source_id": source["id"],
                    "plugins": [{"id": "linux.pslist.PsList"}],
                },
            )
            .raise_for_status()
            .json()
        )
        deadline = monotonic() + 8
        while monotonic() < deadline:
            run = client.get(f"{prefix}/runs/{response['id']}").raise_for_status().json()
            if run["status"] in {"complete", "failed", "needs_symbols"}:
                break
            sleep(0.05)
        if not complete:
            assert run["status"] == "needs_symbols", run
            assert run["symbol_resolution"]["status"] == "manual"
            assert run["results"] == []
            assert visited == []
            return
        assert run["status"] == "complete", run
        assert run["symbol_resolution"]["status"] == "resolved"
        assert run["symbol_resolution"]["sha256"] == hashlib.sha256(payload).hexdigest()
        assert len(run["results"]) == 1
        assert run["results"][0]["row_count"] == 1
        assert visited == [memory_symbols.LINUX_INDEX, ASSET]


@pytest.mark.skipif(sys.platform != "linux", reason="The Host worker targets Linux")
@pytest.mark.parametrize(
    "scan_complete, change_capture, hint",
    [(True, False, WIN), (False, False, None), (True, True, None)],
)
def test_windows_symbol_failure_keeps_only_a_candidate_from_the_original_capture(
    tmp_path, monkeypatch, scan_complete, change_capture, hint
):
    from time import monotonic, sleep

    from fastapi.testclient import TestClient

    from fireblade.web import memory_jobs
    from fireblade.web.server import create_app

    monkeypatch.delenv("FIREBLADE_OFFLINE", raising=False)
    root = tmp_path / "cases"
    captures = []

    def refuse_download(_):
        if change_capture:
            captures[0].chmod(0o600)
            captures[0].write_bytes(b"changed capture sample")
        return httpx.Response(403)

    monkeypatch.setattr(
        memory_jobs,
        "MemorySymbolResolver",
        lambda: resolver(httpx.MockTransport(refuse_download)),
    )
    plugin = "windows.pslist.PsList"
    probe = {
        "version": 1,
        "os": "windows",
        "status": "identified",
        "scan_complete": scan_complete,
        "hints": [WIN | {"extra": "private worker diagnostic"}],
    }
    script = tmp_path / "memory_worker.py"
    script.write_text(f"""
import json
import sys
from pathlib import Path
if sys.argv[1] == 'catalog':
    print(json.dumps([{{'id': {plugin!r}}}]))
else:
    output = Path(sys.argv[sys.argv.index('--output') + 1])
    request = json.loads(Path(sys.argv[sys.argv.index('--request') + 1]).read_text())
    capture = Path(request['source_path']).stat()
    assert request['source_identity'] == [
        capture.st_dev, capture.st_ino, capture.st_size, capture.st_mtime_ns, capture.st_ctime_ns,
    ]
    metadata = {probe!r} if sys.argv[1] == 'probe' else {{
        'version': 1, 'files': [], 'results': [{{
            'plugin_id': {plugin!r}, 'requires_symbols': True, 'status': 'error',
        }}],
    }}
    (output / 'manifest.json').write_text(json.dumps(metadata))
""")
    with TestClient(create_app(root, memory_worker=[sys.executable, str(script)])) as client:
        case = (
            client.post("/api/cases", json={"name": "Windows symbol failure"})
            .raise_for_status()
            .json()["id"]
        )
        prefix = f"/api/cases/{case}/memory"
        source = (
            client.post(
                f"{prefix}/sources",
                params={"name": "windows.raw", "os": "windows"},
                content=b"Windows symbol fixture",
                headers={"content-type": "application/octet-stream"},
            )
            .raise_for_status()
            .json()
        )
        captures.append(root / case / "evidence" / "memory" / f"{source['id']}.data")
        run = (
            client.post(
                f"{prefix}/runs", json={"source_id": source["id"], "plugins": [{"id": plugin}]}
            )
            .raise_for_status()
            .json()
        )
        deadline = monotonic() + 8
        while run["status"] in {"queued", "running"} and monotonic() < deadline:
            sleep(0.05)
            run = client.get(f"{prefix}/runs/{run['id']}").raise_for_status().json()
        if change_capture:
            assert run["status"] == "failed", run
            assert "changed after it was acquired" in run["error"]
            assert "symbol_resolution" not in run
            return
        assert run["status"] == "needs_symbols", run
        resolution = run["symbol_resolution"]
        assert resolution["status"] == "manual"
        assert "403" in resolution["message"]
        assert resolution.get("hint") == hint


@requires_host_storage
def test_linux_symbols_accept_the_escaped_debian_release_asset(tmp_path, monkeypatch):
    monkeypatch.delenv("FIREBLADE_OFFLINE", raising=False)
    store, scratch = workspace(tmp_path)
    asset = ASSET.replace("kernel.json.xz", "kernel-deb7u2%2Bamd64.json.xz")
    payload = isf(BANNER)

    def fetch(request):
        if str(request.url) == memory_symbols.LINUX_INDEX:
            return httpx.Response(200, json={BANNER.rstrip(b"\n\0").decode(): [asset]})
        assert str(request.url) == asset
        return httpx.Response(200, content=payload)

    item = resolver(httpx.MockTransport(fetch)).resolve([HINT_LINUX], store, scratch)
    assert item["name"] == "kernel-deb7u2+amd64.json.xz"
