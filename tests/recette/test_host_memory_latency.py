import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

RECORDED_PATH = "collections/known memory/processes.csv"
GRID = {
    "recorded_path": RECORDED_PATH,
    "offset": 0,
    "limit": 50,
    "columns": ["#", "Process"],
    "total": 1,
    "grouped": False,
    "rows": [[1, "PREVIEW_NOT_FOR_REPORT"]],
}


@pytest.fixture
def host_url():
    servers = []

    def start(respond):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                status, payload = respond(urlsplit(self.path))
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # The timeout test disconnects before the server replies.

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        servers.append((server, thread))
        return f"http://127.0.0.1:{server.server_port}"

    yield start
    for server, thread in servers:
        server.shutdown()
        thread.join()
        server.server_close()


def options(url, *args):
    return [
        "--url",
        url,
        "--analysis-index",
        "3",
        "--recorded-path",
        RECORDED_PATH,
        "--duration",
        "0.25",
        "--interval",
        "0.1",
        "--http-timeout",
        "0.15",
        *args,
    ]


def test_driver_probes_use_the_prefix_and_run_independently(host_url):
    grid_requested = threading.Event()

    def respond(url):
        if url.path == "/case/known/health":
            return (200, {"status": "ok"}) if grid_requested.wait(0.2) else (503, {})
        if url.path == "/case/known/api/cases/known/analyses/3/rows" and parse_qs(url.query) == {
            "limit": ["50"],
            "recorded_path": [RECORDED_PATH],
        }:
            grid_requested.set()
            return 200, GRID
        return 404, {}

    url = host_url(respond) + "/case/known/"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.recette.host_memory_latency",
            *options(url, "--expected-rows", "1", "--max-p95", "1"),
        ],
        capture_output=True,
        text=True,
        timeout=3,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    output = result.stdout
    assert "PREVIEW_NOT_FOR_REPORT" not in output
    assert RECORDED_PATH not in output
    report = json.loads(output)
    assert report["mode"] == "driver" and report["case_id"] == "known"
    assert report["status"] == "pass"
    for probe in report["probes"].values():
        assert 1 <= probe["successes"] == probe["attempts"] <= 3
        assert probe["timeouts"] == probe["errors"] == 0
        assert 0 < probe["p95_s"] < 1


@pytest.mark.parametrize(
    ("reply", "count"),
    [
        ({**GRID, "recorded_path": "another result"}, "errors"),
        ({**GRID, "rows": []}, "errors"),
        ({**GRID, "total": 0, "rows": []}, "errors"),
        (None, "timeouts"),
    ],
    ids=["wrong-identity", "incomplete-page", "wrong-total", "socket-timeout"],
)
def test_invalid_grid_does_not_contaminate_health_measurements(host_url, capsys, reply, count):
    from scripts.recette import host_memory_latency

    def respond(url):
        if url.path == "/health":
            return 200, {"status": "ok"}
        if reply is None:
            time.sleep(0.4)
        return 200, reply

    url = host_url(respond)
    assert host_memory_latency.main(options(url, "--case-id", "known", "--expected-rows", "1")) == 1
    report = json.loads(capsys.readouterr().out)
    health, grid = report["probes"]["health"], report["probes"]["grid"]
    assert report["status"] == "fail"
    assert health["successes"] > 0 and health["errors"] == health["timeouts"] == 0
    assert grid["successes"] == 0 and grid["p95_s"] is None
    assert grid[count] > 0


@pytest.mark.parametrize(
    ("status", "count", "exit_code"), [(200, "successes", 0), (503, "errors", 1)]
)
def test_request_started_inside_window_can_finish_after_it(
    host_url, capsys, status, count, exit_code
):
    from scripts.recette import host_memory_latency

    def respond(url):
        if url.path == "/health":
            return 200, {"status": "ok"}
        time.sleep(0.2)
        return status, GRID

    args = options(
        host_url(respond), "--case-id", "known", "--duration", "0.1", "--http-timeout", "0.5"
    )
    before = time.time()
    actual_exit_code = host_memory_latency.main(args)
    report = json.loads(capsys.readouterr().out)
    assert actual_exit_code == exit_code
    grid = report["probes"]["grid"]
    assert grid["attempts"] == grid[count] == 1
    assert grid["timeouts"] == 0
    assert 0.2 <= report["elapsed_s"]
    assert before <= report["started_unix_s"] <= time.time()


def test_unmet_p95_threshold_fails_even_with_two_successful_probes(host_url, capsys):
    from scripts.recette import host_memory_latency

    def respond(url):
        return 200, {"status": "ok"} if url.path == "/health" else GRID

    args = options(host_url(respond), "--case-id", "known", "--max-p95", "0.000000001")
    assert host_memory_latency.main(args) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "fail"
    assert all(probe["p95_s"] > 0.000000001 for probe in report["probes"].values())


def test_subtick_response_duration_cannot_pass_a_one_nanosecond_threshold(monkeypatch):
    from types import SimpleNamespace

    from scripts.recette import host_memory_latency

    elapsed_ns = 0

    def precise_clock():
        return elapsed_ns / 1_000_000_000

    def coarse_clock():
        # Windows Python 3.11/3.12 monotonic can use GetTickCount64.
        return (elapsed_ns // 15_625_000) * 15_625_000 / 1_000_000_000

    def sleep(seconds):
        nonlocal elapsed_ns
        elapsed_ns += round(seconds * 1_000_000_000)

    def request(method, path):
        nonlocal elapsed_ns
        assert (method, path) == ("GET", "/health")
        elapsed_ns += 100_000
        return {"status": "ok"}

    monkeypatch.setattr(
        host_memory_latency,
        "time",
        SimpleNamespace(monotonic=coarse_clock, perf_counter=precise_clock, sleep=sleep),
    )
    probes = host_memory_latency.measure(
        SimpleNamespace(timeout=1, json=request),
        {"health": ("/health", lambda body: body == {"status": "ok"})},
        start_deadline=0.25,
        interval=0.25,
    )
    assert probes["health"] == {
        "attempts": 1,
        "successes": 1,
        "errors": 0,
        "timeouts": 0,
        "p95_s": 0.0001,
    }
    assert probes["health"]["p95_s"] > 0.000000001


@pytest.mark.parametrize(
    ("threshold", "failure", "exit_code"),
    [([], "errors", 0), (["--max-p95", "1"], "errors", 1), (["--max-p95", "1"], "timeouts", 1)],
)
def test_qualification_fails_on_missed_samples_even_if_p95_passes(
    host_url, capsys, threshold, failure, exit_code
):
    from scripts.recette import host_memory_latency

    first_grid_request = threading.Event()

    def respond(url):
        if url.path == "/health":
            return 200, {"status": "ok"}
        if not first_grid_request.is_set():
            first_grid_request.set()
            if failure == "errors":
                return 503, {}
            time.sleep(0.4)
        return 200, GRID

    args = options(host_url(respond), "--case-id", "known", *threshold)
    actual_exit_code = host_memory_latency.main(args)
    report = json.loads(capsys.readouterr().out)
    assert report["probes"]["grid"][failure] == 1
    assert all(0 < probe["p95_s"] < 1 for probe in report["probes"].values())
    assert actual_exit_code == exit_code
    assert report["status"] == ("fail" if exit_code else "pass")


def test_p95_uses_the_nineteenth_of_twenty_successes_only():
    from scripts.recette import host_memory_latency

    samples = [("success", 2.0), ("timeout", None), ("error", None)]
    samples.extend(("success", value / 100) for value in range(19, 0, -1))

    assert host_memory_latency.summarize(samples) == {
        "attempts": 22,
        "successes": 20,
        "errors": 1,
        "timeouts": 1,
        "p95_s": 0.19,
    }


@pytest.mark.parametrize(
    "extra",
    [
        ["--case-id", "elsewhere"],
        ["--duration", "inf"],
        ["--interval", "0"],
        ["--http-timeout", "nan"],
    ],
)
def test_invalid_target_or_sampling_budget_is_rejected_before_requests(extra):
    from scripts.recette import host_memory_latency

    with pytest.raises(SystemExit) as error:
        host_memory_latency.main(options("http://127.0.0.1:1/case/known/", *extra))
    assert error.value.code == 2
