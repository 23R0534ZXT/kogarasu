#!/usr/bin/env python3
"""Measure Host and native grid latency alongside a memory acquisition.

    python -m scripts.recette.host_memory_latency --url http://127.0.0.1:8080 \
        --case-id CASE_ID --analysis-index 0 --recorded-path 'collections/result.csv' \
        --duration 120 --interval 0.35 --max-p95 1 > latency.json

Choose an already published grid. With a Driver /case/CASE_ID/ URL, the case
comes from that URL. Both probes issue read-only GET requests and time complete,
validated responses. The first grid page contains at most 50 rows. Each probe
has at most one request in flight. Each request started during the sampling
window has its full timeout to complete. Both probes need a success. With
--max-p95, both p95 values must be below the threshold and every request must
succeed. The report contains the window's Unix start time and no response bodies.
"""

import argparse
import http.client
import json
import math
import re
import threading
import time
from urllib.parse import urlencode

from scripts.recette.host_memory import CheckFailed, Host

GRID_LIMIT = 50


def valid_grid(payload, recorded_path, expected_rows):
    if not isinstance(payload, dict):
        return False
    total, rows, columns = (payload.get(key) for key in ("total", "rows", "columns"))
    return (
        payload.get("recorded_path") == recorded_path
        and payload.get("grouped") is False
        and payload.get("offset") == 0
        and payload.get("limit") == GRID_LIMIT
        and type(total) is int
        and total >= 0
        and (expected_rows is None or total == expected_rows)
        and isinstance(columns, list)
        and len(columns) > 0
        and isinstance(rows, list)
        and len(rows) == min(total, GRID_LIMIT)
        and all(isinstance(row, list) for row in rows)
    )


def summarize(samples):
    successes = sorted(seconds for outcome, seconds in samples if outcome == "success")
    return {
        "attempts": len(samples),
        "successes": len(successes),
        "errors": sum(outcome == "error" for outcome, _ in samples),
        "timeouts": sum(outcome == "timeout" for outcome, _ in samples),
        "p95_s": successes[math.ceil(0.95 * len(successes)) - 1] if successes else None,
    }


def measure(host, targets, start_deadline, interval):
    finish_deadline = start_deadline + host.timeout
    guard = threading.Lock()
    samples = {name: [] for name in targets}

    def poll(name, path, validate):
        readings = samples[name]
        while True:
            with guard:
                started = time.perf_counter()
                if started >= start_deadline:
                    return
                readings.append(("timeout", None))
            try:
                payload = host.json("GET", path)
                outcome = "success" if validate(payload) else "error"
            except TimeoutError:
                outcome = "timeout"
            except (OSError, http.client.HTTPException, ValueError):
                outcome = "error"
            with guard:
                finished = time.perf_counter()
                if finished <= started + host.timeout:
                    readings[-1] = (outcome, finished - started)
            time.sleep(max(0, min(start_deadline, started + interval) - time.perf_counter()))

    # The socket timeout measures inactivity. Bound the full wait even if a
    # server trickles data or name resolution blocks after the last start.
    workers = [
        threading.Thread(target=poll, args=(name, path, validate), daemon=True)
        for name, (path, validate) in targets.items()
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(max(0, finish_deadline - time.perf_counter()))
    with guard:
        return {name: summarize(readings) for name, readings in samples.items()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", required=True, help="Host origin or Driver /case/CASE_ID/ URL")
    parser.add_argument("--case-id", help="Existing case ID (inferred from a Driver URL)")
    parser.add_argument("--analysis-index", type=int, required=True, help="Zero-based grid index")
    parser.add_argument("--recorded-path", required=True, help="Published grid's recorded_path")
    parser.add_argument("--expected-rows", type=int, help="Verify the source's known total rows")
    parser.add_argument(
        "--duration",
        type=float,
        default=60,
        help="Sampling window in seconds (default: %(default)s)",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=0.35,
        help="Start interval in seconds (default: %(default)s)",
    )
    parser.add_argument(
        "--http-timeout",
        type=float,
        default=5,
        help="Socket timeout in seconds (default: %(default)s)",
    )
    parser.add_argument(
        "--max-p95", type=float, help="Both p95 values must be below this in seconds"
    )
    args = parser.parse_args(argv)

    if not 0.1 <= args.duration <= 3600 or not 0.1 <= args.interval <= 60:
        parser.error("Use a duration of 0.1–3600 s and an interval of 0.1–60 s")
    if not 0.01 <= args.http_timeout <= 60:
        parser.error("Use a socket timeout of 0.01–60 s")
    if args.max_p95 is not None and not (math.isfinite(args.max_p95) and args.max_p95 > 0):
        parser.error("Use a positive, finite p95 threshold")
    if args.analysis_index < 0 or not args.recorded_path.strip():
        parser.error("Choose a nonnegative index and a published recorded_path")
    if args.expected_rows is not None and args.expected_rows < 0:
        parser.error("Choose a nonnegative expected row count")

    try:
        host = Host(args.url, args.http_timeout)
    except CheckFailed as exc:
        parser.error(str(exc))
    case_id = args.case_id or host.driver_case
    if not case_id or not re.fullmatch(r"[A-Za-z0-9_-]+", case_id):
        parser.error("Choose an existing case ID")
    if host.driver_case and host.driver_case != case_id:
        parser.error("Case ID does not match the Driver URL")

    grid_path = f"/api/cases/{case_id}/analyses/{args.analysis_index}/rows"
    grid_query = urlencode({"limit": GRID_LIMIT, "recorded_path": args.recorded_path})
    targets = {
        "health": ("/health", lambda body: isinstance(body, dict) and body.get("status") == "ok"),
        "grid": (
            f"{grid_path}?{grid_query}",
            lambda body: valid_grid(body, args.recorded_path, args.expected_rows),
        ),
    }
    started_unix_s = time.time()
    # Older Windows monotonic clocks can quantize a fast response to zero.
    # Keep request durations and all deadlines on the high-resolution clock.
    started = time.perf_counter()
    probes = measure(host, targets, started + args.duration, args.interval)
    passed = all(
        probe["p95_s"] is not None
        and (
            args.max_p95 is None
            or (probe["successes"] == probe["attempts"] and probe["p95_s"] < args.max_p95)
        )
        for probe in probes.values()
    )
    print(
        json.dumps(
            {
                "status": "pass" if passed else "fail",
                "mode": "driver" if host.driver_case else "direct",
                "case_id": case_id,
                "analysis_index": args.analysis_index,
                "grid_limit": GRID_LIMIT,
                "expected_rows": args.expected_rows,
                "duration_s": args.duration,
                "interval_s": args.interval,
                "http_timeout_s": args.http_timeout,
                "max_p95_s": args.max_p95,
                "started_unix_s": started_unix_s,
                "elapsed_s": round(time.perf_counter() - started, 3),
                "probes": probes,
            },
            indent=2,
        )
    )
    return int(not passed)


if __name__ == "__main__":
    raise SystemExit(main())
