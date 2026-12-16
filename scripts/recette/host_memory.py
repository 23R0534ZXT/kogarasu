#!/usr/bin/env python3
"""Qualify PsList on an existing Host using a public fixture or an acquired capture.

    python -m scripts.recette.host_memory --url http://127.0.0.1:8080 \
        --fixtures /path/to/fixtures --family linux > report.json

    python -m scripts.recette.host_memory --url http://127.0.0.1:8080 \
        --capture owned.raw --symbol exact.json --oracle oracle.json --family linux \
        --minimum-capture-bytes 8589934592 > report.json

The independent JSON oracle has version 1 and a family (linux or windows).
Its capture and symbol objects each have size in bytes and sha256. Its pslist
object has rows, csv_sha256, pids_sha256 and pivot_pid. Compute pids_sha256
over the compact JSON array of sorted integer PIDs. The CSV hash covers the
exact expected export bytes.

For Driver, pass the existing case URL ending in /case/CASE_ID/. The case and
its results remain available for review. The JSON receipt records client-side
elapsed time per verified phase. Transfer and scan rates use the logical
capture size. Grid and export rates use the HTTP response body sizes.
"""

import argparse
import csv
import hashlib
import http.client
import io
import json
import re
import time
import uuid
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

from scripts.recette.qualify_memory_fixtures import FIXTURES, sha256

ORACLES = {
    "linux": (
        "symbols-linux/linux/Debian_3.2.57-3+deb7u2_3.2.0-4-amd64_x64.json.xz",
        "c145cf7760899485869ae8981d9498ef950be0cc248f973f7f8eeb5c53a63f61",
        "d670b224331508ed4d3d9c2234d09345a1833d413c257560df5bdf23f7840630",
        1,
    ),
    "windows": (
        "symbols-windows/windows/ntkrnlmp.pdb/167FE94B5641C005AC3036212A01F8DC-1.json",
        "17fcda47d3dc232b1ef4a56e255c737f57954191d54ec301acd348096b92c5ce",
        "fe4161748fb230583d7de87a7ab287af209ba32302a82c2b9f067a5c3ab00291",
        4,
    ),
}
CHUNK_BYTES = 8 * 1024**2
MAX_RESPONSE_BYTES = 8 * 1024**2
MAX_ORACLE_BYTES = 64 * 1024
GRID_PAGE_ROWS = 1000
ACTIVE = {"queued", "running", "publishing", "pausing", "cancelling"}


class CheckFailed(ValueError):
    """A Host response differs from the fixture or protocol contract."""


class HTTPFailure(CheckFailed):
    def __init__(self, method, status):
        super().__init__(f"Host {method} returned HTTP {status}")
        self.status = status


def require(condition, message):
    if not condition:
        raise CheckFailed(message)


def load_oracle(path, family, report):
    require(path.is_file(), "Choose an oracle JSON file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_ORACLE_BYTES + 1)
    require(len(raw) <= MAX_ORACLE_BYTES, "Oracle JSON exceeds the recipe limit")
    try:
        oracle = json.loads(raw)
        require(
            type(oracle["version"]) is int and oracle["version"] == 1, "Unsupported oracle version"
        )
        require(oracle["family"] == family, "Oracle family differs from --family")
        for label in ("capture", "symbol"):
            size = oracle[label]["size"]
            require(
                type(size) is int and size > 0, f"Oracle {label} size must be a positive integer"
            )
        pslist = oracle["pslist"]
        require(
            type(pslist["rows"]) is int and pslist["rows"] > 0,
            "Oracle PsList rows must be a positive integer",
        )
        require(
            type(pslist["pivot_pid"]) is int and pslist["pivot_pid"] >= 0,
            "Oracle PsList pivot must be a nonnegative integer",
        )
        for entry, key in (
            (oracle["capture"], "sha256"),
            (oracle["symbol"], "sha256"),
            (pslist, "csv_sha256"),
            (pslist, "pids_sha256"),
        ):
            value = entry[key]
            require(
                isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{64}", value),
                f"Oracle {key} must contain 64 hexadecimal digits",
            )
            entry[key] = value.lower()
    except (KeyError, TypeError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise CheckFailed("Oracle does not match the version 1 JSON schema") from exc
    report["oracle_sha256"] = hashlib.sha256(raw).hexdigest()
    return oracle


def record_timing(timings, phase, started, size):
    seconds = time.monotonic() - started
    timings[phase] = {
        "seconds": round(seconds, 6),
        "bytes": size,
        "bytes_per_second": round(size / seconds, 3) if seconds else None,
    }


class Host:
    def __init__(self, url, timeout):
        self.url = urlsplit(url)
        require(
            self.url.scheme in {"http", "https"} and self.url.hostname, "Choose an HTTP(S) Host URL"
        )
        require(
            not any((self.url.username, self.url.password, self.url.query, self.url.fragment)),
            "The Host URL must contain only its origin and optional case prefix",
        )
        self.prefix = self.url.path.rstrip("/")
        route = re.fullmatch(r"/case/([A-Za-z0-9_-]+)", self.prefix)
        require(not self.prefix or route, "Use the Host origin or the Driver /case/CASE_ID/ URL")
        self.driver_case = route[1] if route else None
        self.timeout = timeout

    def request(
        self, method, path, *, expected=200, body=None, binary=None, size=None, timeout=None
    ):
        headers = {}
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        else:
            data = binary
            if binary is not None:
                headers["Content-Type"] = "application/octet-stream"
                headers["Content-Length"] = str(size if size is not None else len(binary))
        connection_type = (
            http.client.HTTPSConnection
            if self.url.scheme == "https"
            else http.client.HTTPConnection
        )
        connection = connection_type(
            self.url.hostname, self.url.port, timeout=timeout or self.timeout
        )
        try:
            connection.request(method, self.prefix + path, body=data, headers=headers)
            response = connection.getresponse()
            if response.status != expected:
                raise HTTPFailure(method, response.status)
            payload = response.read(MAX_RESPONSE_BYTES + 1)
            require(len(payload) <= MAX_RESPONSE_BYTES, "Host response exceeds the recipe limit")
            return payload
        finally:
            connection.close()

    def json(self, method, path, **options):
        return json.loads(self.request(method, path, **options))


def verify_receipt(item, family, size, digest):
    require(
        item.get("os") == family and item.get("size") == size and item.get("sha256") == digest,
        "Host receipt does not match the local fixture",
    )


def upload_capture(host, memory, path, family, digest, report, *, after_first_chunk=None):
    size = path.stat().st_size
    received = host.json(
        "POST",
        memory + "/uploads",
        expected=201,
        body={
            "name": path.name,
            "os": family,
            "size": size,
            "sha256": digest,
        },
    )
    require(received["offset"] == 0, "Host returned an unexpected initial upload offset")
    report["upload_id"] = received["id"]
    upload = f"{memory}/uploads/{quote(received['id'], safe='')}"
    with path.open("rb") as stream:
        for offset in range(0, size, CHUNK_BYTES):
            count = min(CHUNK_BYTES, size - offset)
            block = stream.read(count)
            require(len(block) == count, "Local capture was truncated during upload")
            chunk = f"{upload}/chunks/{offset}"
            end = offset + count
            try:
                received = host.json("PUT", chunk, binary=block)
            except (OSError, http.client.HTTPException, HTTPFailure) as exc:
                if isinstance(exc, HTTPFailure) and exc.status < 500 and exc.status != 409:
                    raise
                received = host.json("GET", upload)
                if received["offset"] == offset:
                    received = host.json("PUT", chunk, binary=block)
            require(received["offset"] == end, "Host returned an unexpected upload offset")
            if offset == 0 and after_first_chunk is not None:
                after_first_chunk(upload, end, block)
    item = host.json("POST", upload + "/complete", expected=201)
    verify_receipt(item, family, size, digest)
    return item


def choose_symbol(host, memory, path, family, digest):
    listing = host.json("GET", memory)
    require(listing["available"], "Memory worker is unavailable on this Host")
    symbols = [item for item in listing["symbols"] if item["os"] == family]
    size = path.stat().st_size
    if symbols:
        require(
            len(symbols) == 1 and symbols[0]["sha256"] == digest,
            "Use a case with a single matching ISF for this operating system",
        )
        item = symbols[0]
    else:
        query = urlencode({"name": path.name, "os": family})
        with path.open("rb") as stream:
            item = host.json(
                "POST", f"{memory}/symbols?{query}", expected=201, binary=stream, size=size
            )
    verify_receipt(item, family, size, digest)
    return item


def wait_run(host, run_path, timeout, report):
    deadline = time.monotonic() + timeout + host.timeout
    while (remaining := deadline - time.monotonic()) > 0:
        run = host.json("GET", run_path, timeout=min(host.timeout, remaining))
        state = run["status"]
        report["run_status"] = state
        if state not in ACTIVE:
            require(state == "complete", f"PsList ended in state {state}")
            return run
        time.sleep(min(1, remaining))
    raise CheckFailed("PsList did not finish within the polling budget")


def verify_publication(
    host, case, run, run_path, plugin, expected_rows, expected_pids, expected_csv, pivot, timings
):
    results = run["results"]
    require(len(results) == 1, "PsList did not produce one result")
    result = results[0]
    require(
        result["plugin_id"] == plugin
        and result["status"] == "complete"
        and result["row_count"] == expected_rows,
        "PsList publication differs from the expected plugin, status or row count",
    )
    index, recorded_path, attempt = (
        result[key] for key in ("analysis_index", "recorded_path", "attempt")
    )
    require(
        type(index) is int
        and index >= 0
        and recorded_path
        and type(attempt) is int
        and attempt >= 1,
        "PsList publication omitted its grid identity or attempt",
    )

    grid_path = f"/api/cases/{case}/analyses/{index}/rows"
    limit = min(expected_rows, GRID_PAGE_ROWS)
    query = {"recorded_path": recorded_path, "limit": limit}
    started = time.monotonic()
    grid_bytes = host.request("GET", f"{grid_path}?{urlencode(query)}")
    grid = json.loads(grid_bytes)
    require(
        grid["recorded_path"] == recorded_path
        and grid["total"] == expected_rows
        and len(grid["rows"]) == limit,
        "Native grid differs from the published result",
    )
    record_timing(timings, "first_grid", started, len(grid_bytes))

    url = f"{run_path}/results/{quote(plugin, safe='')}/download?attempt={attempt}"
    started = time.monotonic()
    output = host.request("GET", url)
    received_sha = hashlib.sha256(output).hexdigest()
    require(
        received_sha == expected_csv == result["sha256"],
        "CSV SHA-256 differs from the reference or receipt",
    )
    reader = csv.DictReader(io.StringIO(output.decode("utf-8"), newline=""))
    pids = sorted(int(row["PID"]) for row in reader)
    pid_sha = hashlib.sha256(json.dumps(pids, separators=(",", ":")).encode()).hexdigest()
    require(
        len(pids) == expected_rows and pid_sha == expected_pids,
        "CSV PID list differs from the reference",
    )
    record_timing(timings, "export", started, len(output))

    graph = host.json("GET", f"{run_path}/explore")
    references = [
        row
        for node in graph["nodes"]
        if node.get("pid") == pivot
        for row in node["rows"]
        if row["recorded_path"] == recorded_path
        and row["analysis_index"] == index
        and row["plugin"] == plugin
        and row["attempt"] == attempt
    ]
    require(references, "Explore did not link the reference PID to the exact publication")
    query.update(limit=1, source_row=references[0]["row_id"])
    located = host.json("GET", f"{grid_path}?{urlencode(query)}")
    require(
        located["recorded_path"] == recorded_path
        and located["located_row"] == references[0]["row_id"],
        "Native grid could not locate the Explore pivot",
    )
    return {
        "plugin": plugin,
        "rows": expected_rows,
        "csv_sha256": received_sha,
        "pids_sha256": pid_sha,
        "analysis_index": index,
        "grid_verified": True,
        "explore_pivot_pid": pivot,
    }


def qualify(host, args, report):
    family = args.family
    report["stage"] = "fixtures"
    capture = getattr(args, "capture", None)
    if capture is not None:
        oracle = load_oracle(args.oracle, family, report)
        symbol = args.symbol
        capture_sha, symbol_sha = (oracle[key]["sha256"] for key in ("capture", "symbol"))
        expected_rows, expected_pids, expected_csv, pivot = (
            oracle["pslist"][key] for key in ("rows", "pids_sha256", "csv_sha256", "pivot_pid")
        )
    else:
        oracle = None
        capture_name, capture_sha, expected_rows, expected_pids = FIXTURES[family]
        symbol_name, symbol_sha, expected_csv, pivot = ORACLES[family]
        capture, symbol = args.fixtures / capture_name, args.symbol or args.fixtures / symbol_name
        symbol_sha = args.symbol_sha256 or symbol_sha

    require(capture.is_file(), "Choose a regular capture file")
    capture_size = capture.stat().st_size
    minimum = getattr(args, "minimum_capture_bytes", None)
    if minimum is not None:
        report["minimum_capture_bytes"] = minimum
        require(
            capture_size >= minimum,
            f"Local capture size {capture_size} is below the minimum {minimum} bytes",
        )
    if oracle is not None:
        require(
            capture_size == oracle["capture"]["size"], "Local capture size differs from the oracle"
        )
        require(
            symbol.is_file() and symbol.stat().st_size == oracle["symbol"]["size"],
            "Local ISF size differs from the oracle",
        )
    require(sha256(capture) == capture_sha, "Local capture SHA-256 differs from the reference")
    require(sha256(symbol) == symbol_sha, "Local ISF SHA-256 differs from the selected reference")

    timings = report["timings"] = {}
    report["stage"] = "case"
    require(host.json("GET", "/health")["status"] == "ok", "Host /health is unavailable")
    case_id = args.case_id or host.driver_case
    if host.driver_case:
        require(case_id == host.driver_case, "Case ID does not match the Driver URL")
    if not case_id:
        case_id = host.json(
            "POST",
            "/api/cases",
            body={"name": f"Memory qualification {family} {uuid.uuid4().hex[:8]}"},
        )["id"]
    case = quote(case_id, safe="")
    memory = f"/api/cases/{case}/memory"
    report.update(
        case_id=case_id,
        case_created=not (args.case_id or host.driver_case),
        mode="driver" if host.driver_case else "direct",
    )

    report["stage"] = "symbols"
    imported = choose_symbol(host, memory, symbol, family, symbol_sha)
    report["symbol"] = {key: imported[key] for key in ("id", "size", "sha256")}
    report["stage"] = "capture"
    started = time.monotonic()
    source = upload_capture(host, memory, capture, family, capture_sha, report)
    report["capture"] = {key: source[key] for key in ("id", "size", "sha256")}
    record_timing(timings, "verified_transfer", started, source["size"])

    report["stage"] = "pslist"
    plugin = f"volatility3.plugins.{family}.pslist.PsList"
    request_id = f"recette-memory-{uuid.uuid4().hex}"
    report["request_id"] = request_id
    started = time.monotonic()
    run = host.json(
        "POST",
        memory + "/runs",
        expected=202,
        body={
            "source_id": source["id"],
            "plugins": [{"id": plugin}],
            "request_id": request_id,
            "options": {"timeout": args.analysis_timeout},
        },
    )
    report["run_id"] = run["id"]
    run_path = f"{memory}/runs/{quote(run['id'], safe='')}"
    run = wait_run(host, run_path, args.analysis_timeout, report)
    symbols_used = [item["id"] for item in run["symbols"] if item["os"] == family]
    require(
        run["source_id"] == source["id"] and symbols_used == [imported["id"]],
        "Run did not retain the selected source and sole ISF",
    )
    record_timing(timings, "scan", started, source["size"])
    report["stage"] = "publication"
    report["result"] = verify_publication(
        host,
        case,
        run,
        run_path,
        plugin,
        expected_rows,
        expected_pids,
        expected_csv,
        pivot,
        timings,
    )
    report["stage"] = "complete"


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--url", required=True, help="Host origin or existing Driver /case/CASE_ID/ URL"
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--fixtures", type=Path, help="Directory with the public raw fixture and ISF tree"
    )
    source.add_argument(
        "--capture", type=Path, help="Path to an acquired capture. Requires --oracle and --symbol"
    )
    parser.add_argument(
        "--oracle", type=Path, help="Independent PsList oracle in version 1 JSON format"
    )
    parser.add_argument("--family", choices=tuple(FIXTURES), required=True)
    parser.add_argument(
        "--case-id", help="Reuse a case instead of creating one on a standalone Host"
    )
    parser.add_argument("--symbol", type=Path, help="Path to the exact ISF file")
    parser.add_argument(
        "--symbol-sha256", type=str.lower, help="Expected SHA-256 for a custom ISF in fixture mode"
    )
    parser.add_argument(
        "--minimum-capture-bytes", type=int, help="Minimum local capture size checked before HTTP"
    )
    parser.add_argument(
        "--http-timeout", type=int, default=180, help="Socket timeout in seconds (default: 180)"
    )
    parser.add_argument(
        "--analysis-timeout", type=int, default=600, help="Worker timeout in seconds (default: 600)"
    )
    args = parser.parse_args()
    if args.capture and (not args.oracle or not args.symbol or args.symbol_sha256 is not None):
        parser.error("Use --capture with --oracle and --symbol. Put the ISF SHA-256 in the oracle.")
    if args.oracle and not args.capture:
        parser.error("Use --oracle with --capture")
    if args.minimum_capture_bytes is not None and args.minimum_capture_bytes < 0:
        parser.error("Choose a nonnegative minimum capture size")
    if args.symbol_sha256 and (
        not args.symbol or not re.fullmatch(r"[0-9a-f]{64}", args.symbol_sha256)
    ):
        parser.error("Use --symbol-sha256 with --symbol and a 64-digit SHA-256")
    if args.http_timeout < 1 or not 1 <= args.analysis_timeout <= 3600:
        parser.error("Choose a positive HTTP timeout and an analysis timeout between 1 and 3600")
    start = time.monotonic()
    report = {"family": args.family, "stage": "url", "status": "fail"}
    try:
        qualify(Host(args.url, args.http_timeout), args, report)
        report["status"] = "pass"
    except CheckFailed as exc:
        report["error"] = str(exc)
    except (OSError, http.client.HTTPException, KeyError, TypeError, ValueError, csv.Error) as exc:
        report["error"] = type(exc).__name__
    report["seconds"] = round(time.monotonic() - start, 3)
    print(json.dumps(report, indent=2, sort_keys=True))
    return int(report["status"] != "pass")


if __name__ == "__main__":
    raise SystemExit(main())
