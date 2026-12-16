"""Verify the shipped VolWeb stack through its frontend and compare its output with Host."""

import argparse
import csv
import hashlib
import io
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlencode

from websockets.sync.client import connect

from scripts.recette.host_memory import (
    ACTIVE,
    FIXTURES,
    ORACLES,
    Host,
    HTTPFailure,
    choose_symbol,
    require,
    sha256,
    upload_capture,
)
from scripts.recette.qualify_memory_remaining import submit

PLUGIN = "volatility3.plugins.linux.lsmod.Lsmod"
FIELDS = ("Offset", "Module Name", "Code Size", "Taints", "Load Arguments", "File Output")
EXPECTED = "5c984b6a097d1c33ceb9eacacb6467a5c6621bd0fb4ce9dbaa6ea530659a4ea0"


class VolWeb(Host):
    def __init__(self):
        super().__init__("http://127.0.0.1:13000", 30)
        self.token = ""

    def request(self, method, path, *, expected=200, body=None, **_):
        import http.client

        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            headers["Content-Type"] = "application/json"
        connection = http.client.HTTPConnection(
            self.url.hostname, self.url.port, timeout=self.timeout
        )
        try:
            connection.request(method, path, body=data, headers=headers)
            response = connection.getresponse()
            if response.status != expected:
                raise HTTPFailure(method, response.status)
            payload = response.read(8 * 1024**2 + 1)
            require(len(payload) <= 8 * 1024**2, "VolWeb output exceeds the test budget")
            return payload
        finally:
            connection.close()


def flatten(rows):
    for row in rows:
        yield row
        yield from flatten(row.get("__children", ()))


def normalize(value, field):
    if value is None or value in (
        "N/A",
        "<Unreadable>",
        "<Unparsable>",
        "<NotApplicable>",
        "<NotAvailable>",
    ):
        return ""
    if (
        field in ("Offset", "Code Size")
        and isinstance(value, str)
        and value.startswith(("0x", "-0x"))
    ):
        return str(int(value, 16))
    return str(value)


def fingerprint(rows):
    values = [tuple(normalize(row[field], field) for field in FIELDS) for row in rows]
    return len(values), hashlib.sha256(
        json.dumps(sorted(values), separators=(",", ":")).encode()
    ).hexdigest()


def open_volweb(password):
    api = VolWeb()
    front = api.request("GET", "/").decode()
    assets = re.findall(r'<script[^>]+src="([^"]+)"', front)
    require(
        assets and all(asset.startswith("/") for asset in assets),
        "Frontend did not expose its built bundle",
    )
    require(len(api.request("GET", assets[0])) > 1000, "Frontend bundle did not load")
    api.request("GET", "/api/evidences/", expected=401)
    api.token = api.json(
        "POST", "/core/token/", body={"username": "memory-recipe", "password": password}
    )["access"]
    return api


def add_volweb_evidence(api, capture):
    case = api.json(
        "POST",
        "/api/cases/",
        expected=201,
        body={"name": f"Memory recipe {capture.stem}", "description": "Memory qualification"},
    )
    evidence = api.json(
        "POST",
        "/api/evidences/",
        expected=201,
        body={
            "name": capture.name,
            "etag": sha256(capture),
            "os": "linux",
            "linked_case": case["id"],
            "source": "FILESYSTEM",
            "url": f"file:///fixtures/{capture.name}",
            "status": -2,
        },
    )
    return evidence["id"]


def volweb_analyse(api, identifier, session, plugins):
    notifications = {}
    started = time.monotonic()
    with connect(
        f"ws://127.0.0.1:13000/ws/engine/{identifier}/",
        additional_headers={"Cookie": "sessionid=" + session},
        origin="http://127.0.0.1:13000",
        open_timeout=10,
    ) as socket:
        api.json(
            "POST",
            "/api/evidence/tasks/selective-extraction/",
            body={
                "id": identifier,
                "plugins": plugins,
                "plugin_timeout": 120,
                "run_timeliner": False,
            },
        )
        deadline = time.monotonic() + 180
        while "finished" not in notifications and (remaining := deadline - time.monotonic()) > 0:
            message = json.loads(socket.recv(timeout=remaining))["message"]
            if message.get("name") == "selective_extraction":
                notifications[message["status"]] = message.get("result")
    require(
        notifications == {"started": None, "finished": "true"},
        f"Wrong WebSocket states: {notifications}",
    )
    outputs = {}
    for plugin in plugins:
        body = api.json("GET", f"/api/evidence/{identifier}/plugin/{plugin}/")
        outputs[plugin] = list(flatten(body["artefacts"]))
    return outputs, time.monotonic() - started, notifications


def volweb_result(capture, session, password):
    api = open_volweb(password)
    identifier = add_volweb_evidence(api, capture)
    outputs, elapsed, notifications = volweb_analyse(api, identifier, session, [PLUGIN])
    rows, digest = fingerprint(outputs[PLUGIN])
    return {
        "rows": rows,
        "canonical_sha256": digest,
        "seconds": elapsed,
        "websocket": notifications,
    }


def host_result(capture, symbol):
    host = Host("http://127.0.0.1:8080", timeout=60)
    start = time.monotonic()
    case = host.json("POST", "/api/cases", body={"name": "Wheezy recipe"})["id"]
    memory = f"/api/cases/{case}/memory"
    choose_symbol(host, memory, symbol, "linux", ORACLES["linux"][1])
    source = upload_capture(host, memory, capture, "linux", FIXTURES["linux"][1], {})
    upload_s = time.monotonic() - start
    start = time.monotonic()
    path, run = submit(host, memory, source["id"], [{"id": PLUGIN}])
    [result] = run["results"]
    require(result["status"] == "complete", f"Lsmod did not complete: {result}")
    raw = host.request("GET", f"{path}/results/{PLUGIN}/download?attempt={result['attempt']}")
    parsed = csv.DictReader(io.StringIO(raw.decode("utf-8"), newline=""))
    rows, digest = fingerprint(parsed)
    grid = host.json(
        "GET",
        f"/api/cases/{case}/analyses/{result['analysis_index']}/rows?"
        + urlencode({"recorded_path": result["recorded_path"], "limit": 50}),
    )
    require(
        grid["total"] == rows and len(grid["rows"]) == 50, "Host grid differs from Lsmod export"
    )
    analysis_s = time.monotonic() - start
    extracted = host_inode(host, memory, source["id"])
    return {
        "rows": rows,
        "canonical_sha256": digest,
        "seconds": analysis_s,
        "verified_import_s": upload_s,
        "inode_extraction": extracted,
    }


def host_inode(host, memory, source):
    plugin = "volatility3.plugins.linux.pagecache.InodePages"
    run = host.json(
        "POST",
        f"{memory}/runs",
        expected=202,
        body={
            "source_id": source,
            "operation": "extract",
            "options": {"timeout": 120},
            "plugins": [{"id": plugin, "parameters": {"inode": 0x88001ABDC170}}],
        },
    )
    path = f"{memory}/runs/{run['id']}"
    deadline = time.monotonic() + 150
    while run["status"] in ACTIVE and time.monotonic() < deadline:
        time.sleep(1)
        run = host.json("GET", path)
    require(
        run["status"] == "complete" and len(run["files"]) == 1,
        f"InodePages did not publish its witness: {run['status']}",
    )
    [receipt] = run["files"]
    payload = host.request("GET", f"{path}/files/{receipt['id']}")
    digest = hashlib.sha256(payload).hexdigest()
    require(
        len(payload) == 4
        and digest
        == receipt["sha256"]
        == "4bd6ee7a952f4a9e4a244c82e658937ee84246b07ec8562fac95a1f9e387aabb",
        "Extracted file differs from the physical-byte oracle",
    )
    return {"bytes": len(payload), "sha256": digest}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--symbol", type=Path, required=True)
    parser.add_argument("--session", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    require(sha256(args.capture) == FIXTURES["linux"][1], "Wrong Wheezy capture")
    report = {"host": host_result(args.capture, args.symbol)}
    print(json.dumps(report), flush=True)
    report["volweb"] = volweb_result(
        args.capture, args.session.read_text().strip(), os.environ["VOLWEB_RECIPE_PASS"]
    )
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)
    for result in report.values():
        require(
            result["rows"] == 79 and result["canonical_sha256"] == EXPECTED,
            f"Lsmod differs from baseline: {result}",
        )


if __name__ == "__main__":
    main()
