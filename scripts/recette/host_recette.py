"""Recette of the Host: import a known pack through the real service and compare with what is known.

A forensic tool is trusted for what it can account for. This script puts a pack of evidence whose
content is known (the test pack, built by ``scripts.test_pack.package``) through the Host, then
checks, one line at a time, that every file is accounted for and that each family of rows has the
count the pack's own ``RESULTATS-ATTENDUS.json`` states. Every check ends as one of:

``pass``         what was measured is what was expected;
``fail``         it is not;
``known-limit``  the pinned dirty Shellbags fixture's documented partial registry read;
``info``         measured and reported, not yet pinned: the first runs on real artifacts calibrate it.

Without ``--strict`` only the failures of checks that are already pinned fail the run; with it,
every measured difference does. The report is JSON, so a run is kept and compared with the next.

    python -m scripts.recette.host_recette --pack PACK --image fireblade:ci --report report.json
    python -m scripts.recette.host_recette --pack PACK --url http://127.0.0.1:8080 --server-pack /pack
"""

from __future__ import annotations

import argparse
import json
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

from fireblade.core.i18n import english

PASS, FAIL, LIMIT, INFO = "pass", "fail", "known-limit", "info"
# The public UsrClass.dat fixture intentionally has no transaction logs. This
# is the particular reviewed input, not a general exemption for dirty hives.
DIRTY_SHELLBAGS_SHA256 = "dc43388d50ecfadd85053e2345f62324c2b0b2901a6945d480a2899f0e8c5185"
DETECTION_DONE = "done"


@dataclass
class Check:
    name: str
    expected: object
    actual: object
    verdict: str
    note: str = ""


def request(base: str, method: str, path: str, data: dict | None = None, form: dict | None = None):
    """One call to the service; the answer is JSON, and a refusal is raised with its sentence."""
    body = None
    headers = {"Accept": "application/json"}
    if data is not None:
        body = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    elif form is not None:
        boundary = uuid.uuid4().hex
        lines = []
        for key, value in form.items():
            lines += [
                f"--{boundary}",
                f'Content-Disposition: form-data; name="{key}"',
                "",
                str(value),
            ]
        lines += [f"--{boundary}--", ""]
        body = "\r\n".join(lines).encode()
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    call = urllib.request.Request(base + path, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(call, timeout=120) as answer:
            return json.loads(answer.read().decode("utf-8") or "null")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"{method} {path}: {exc.code} {detail}") from exc


def wait_for(base: str, seconds: float = 90.0) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if request(base, "GET", "/health").get("status") == "ok":
                return
        except (RuntimeError, OSError, urllib.error.URLError):
            time.sleep(1)
    raise RuntimeError("the service did not answer on /health")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Container:
    """The real image, with the pack mounted read-only: what a user would run."""

    def __init__(self, image: str, pack: Path):
        self.image, self.pack = image, pack
        self.name = "fireblade-recette-" + uuid.uuid4().hex[:8]
        self.cases = Path(tempfile.mkdtemp(prefix="recette-cases-"))
        self.port = free_port()

    def __enter__(self):
        self.cases.chmod(0o777)  # the image runs as its own user
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                self.name,
                "-p",
                f"127.0.0.1:{self.port}:8080",
                "-v",
                f"{self.cases}:/data/cases",
                "-v",
                f"{self.pack}:/pack:ro",
                self.image,
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        return f"http://127.0.0.1:{self.port}"

    def __exit__(self, *_):
        logs = subprocess.run(["docker", "logs", self.name], capture_output=True, text=True)
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True)
        self.logs = (logs.stdout + logs.stderr)[-4000:]


def import_pack(base: str, case_id: str, source: str, organization: str = "artifacts") -> dict:
    started = request(
        base,
        "POST",
        f"/api/cases/{case_id}/import-jobs",
        form={"source": source, "organization": organization},
    )
    deadline = time.monotonic() + 3600
    while time.monotonic() < deadline:
        state = request(base, "GET", f"/api/import-jobs/{started['job']}")
        if state.get("status") not in ("running", "pending", "queued"):
            return state
        time.sleep(2)
    raise RuntimeError("the import did not finish within an hour")


def observe(base: str, case_id: str) -> dict:
    """What the case holds after the import: its analyses and the import report."""
    case = request(base, "GET", f"/api/cases/{case_id}")
    report = request(base, "GET", f"/api/cases/{case_id}/imports?reader_details=true")
    files = [
        item for collection in report.get("collections", []) for item in collection.get("files", [])
    ]
    statuses: dict[str, int] = {}
    for item in files:
        statuses[item.get("status", "?")] = statuses.get(item.get("status", "?"), 0) + 1
    analyses = []
    for entry in case.get("analyses", []):
        info = entry.get("source_info") or {}
        analyses.append(
            {
                "label": entry.get("label", ""),
                "rows": int(info.get("rows") or 0),
                "artifact": str(info.get("artifact") or info.get("path") or ""),
                "parser": str(info.get("parser") or ""),
            }
        )
    return {
        "analyses": analyses,
        "files": files,
        "statuses": statuses,
        "failed_files": sum(
            int(collection.get("failed_files") or 0) for collection in report.get("collections", [])
        ),
    }


def rows_of(observed: dict, label: str) -> int:
    """The rows of the analysis named ``label`` (the Host's own name for a family, as read on screen)."""
    shown = english(label)
    return sum(
        item["rows"] for item in observed["analyses"] if item["label"] in (shown, shown + ".csv")
    )


def _known_dirty_hive_refusal(observed, files_in_pack, job, bad, failed_files):
    result = job.get("result") or {}
    if (
        files_in_pack != 1
        or len(observed["files"]) != 1
        or len(bad) != 1
        or failed_files != 1
        or observed.get("failed_files") != 1
        or result.get("failed_files") != 1
        or result.get("incomplete_members") != 0
    ):
        return False
    source = bad[0]
    if (
        source.get("name") != "UsrClass.dat"
        or source.get("sha256") != DIRTY_SHELLBAGS_SHA256
        or source.get("status") != "attention"
    ):
        return False
    runs = source.get("runs") or []
    by_tool = {run.get("tool"): run for run in runs}
    if len(runs) != 2 or set(by_tool) != {"RECmd", "Shellbags"}:
        return False
    registry, shellbags = by_tool["RECmd"], by_tool["Shellbags"]
    warnings = shellbags.get("warnings") or []
    analyses = observed["analyses"]
    return (
        registry.get("status") == "error"
        and registry.get("output_count") == 0
        and "1 hive(s) could not be processed" in str(registry.get("error", "")).lower()
        and shellbags.get("status") == "complete_with_warnings"
        and shellbags.get("output_count") == 1
        and not shellbags.get("error")
        and not shellbags.get("exit_error")
        and len(warnings) == 1
        and "Dirty hive or invalid checksum" in warnings[0]
        and "transaction recovery was unavailable or incomplete" in warnings[0]
        and len(analyses) == 1
        and analyses[0].get("label") in ("Shellbags", "Shellbags.csv")
        # An artifact-family merge has its own derived source_info and may
        # not repeat the original reader name. The sole recorded output
        # above still binds the analysis to Shellbags.
        and analyses[0].get("parser", "") in ("", "Shellbags")
        and analyses[0].get("rows") == 523
    )


def base_checks(
    observed: dict, files_in_pack: int, job: dict, *, pinned_dirty_hive: bool = False
) -> list[Check]:
    """What every import owes: it ends, every file has a line in the report, nothing is in error."""
    checks = []
    # the files inventory the import writes for the binaries is not a file of the source
    accounted = len(
        [item for item in observed["files"] if "/results/inventory/" not in item.get("path", "")]
    )
    checks.append(
        Check(
            "every-file-accounted-for",
            files_in_pack,
            accounted,
            PASS if accounted == files_in_pack else FAIL,
            "each file of the source has a line, read or not, in the import report",
        )
    )
    bad = [
        item
        for item in observed["files"]
        if item.get("status") in ("error", "failed")
        or any(run.get("status") in ("error", "failed") for run in item.get("runs") or [])
    ]
    # The compact /imports response intentionally need not include all reader
    # runs. The result of the import job accounts for those failures as well.
    result = job.get("result") or {}
    failed_files = max(
        len(bad), int(result.get("failed_files") or 0), int(observed.get("failed_files") or 0)
    )
    known_limit = pinned_dirty_hive and _known_dirty_hive_refusal(
        observed, files_in_pack, job, bad, failed_files
    )
    # A known partial read must announce the partial result, not claim an
    # unqualified success. The exemption is still the exact pinned receipt
    # above, with its two reader dispositions, hash and 523 verified rows.
    expected_status = "complete_with_warnings" if known_limit else "complete"
    checks.insert(
        0,
        Check(
            "import-completes",
            expected_status,
            job.get("status"),
            PASS if job.get("status") == expected_status else FAIL,
            str(job.get("error") or "")[:200],
        ),
    )
    note = "; ".join(f"{item.get('name')}: {item.get('reason')}" for item in bad[:5])
    if known_limit:
        note = (
            "Pinned dirty UsrClass.dat without transaction logs: RECmd refused it and "
            "Shellbags reported a readable-base warning; 523 rows retained. Partial read."
        )
    checks.append(
        Check(
            "no-file-in-error",
            0,
            failed_files,
            LIMIT if known_limit else (PASS if not failed_files else FAIL),
            note,
        )
    )
    incomplete = int(result.get("incomplete_members") or 0)
    checks.append(
        Check("no-incomplete-archive-members", 0, incomplete, PASS if not incomplete else FAIL)
    )
    return checks


def compare(name: str, want, got, note: str = "") -> Check | None:
    return None if want is None else Check(name, want, got, PASS if want == got else INFO, note)


def check_catscale(expected: dict, observed: dict) -> list[Check]:
    """A CatScale collection, extracted or archived: each family holds the rows the parser counted."""
    catscale = expected.get("catscale") or {}
    found = [
        compare(f"catscale-{family}", rows, rows_of(observed, family))
        for family, rows in (catscale.get("families") or {}).items()
    ]
    found.append(
        compare(
            "catscale-total",
            catscale.get("rows"),
            sum(rows_of(observed, family) for family in (catscale.get("families") or {})),
        )
    )
    return [item for item in found if item]


def check_volume(expected: dict, observed: dict) -> list[Check]:
    return [
        item
        for item in [
            compare(
                "volume-rows",
                expected.get("volume_rows"),
                sum(item["rows"] for item in observed["analyses"]),
            )
        ]
        if item
    ]


def check_exports(expected: dict, observed: dict) -> list[Check]:
    """The csv and the tsv carry the same schema and are read as one family: their rows add up."""
    want = expected.get("exports_rows")
    # the files inventory (one line per binary of the pack) is not an export of the pack
    listed = "/results/inventory/"
    readable = sum(
        1
        for item in observed["files"]
        if item.get("status") == "complete"
        and listed not in item.get("path", "")
        and "Inventory" not in item.get("tools", [])
    )
    got = sum(
        item["rows"] for item in observed["analyses"] if "inventory" not in item["label"].lower()
    )
    return (
        [
            Check(
                "exports-rows",
                want * readable,
                got,
                PASS if readable and got == want * readable else INFO,
                f"{readable} readable files of {want} rows each",
            )
        ]
        if want is not None
        else []
    )


def check_webcache(expected: dict, observed: dict) -> list[Check]:
    return [
        item
        for item in [
            compare(
                "webcache-rows-including-metadata",
                expected.get("webcache_rows_including_metadata"),
                sum(item["rows"] for item in observed["analyses"]),
            )
        ]
        if item
    ]


def check_evtx(expected: dict, observed: dict) -> list[Check]:
    got = sum(item["rows"] for item in observed["analyses"] if "evtx" in item["label"].lower())
    checks = [item for item in [compare("evtx-events", expected.get("evtx_events"), got)] if item]
    detection = observed.get("detection")
    if detection is None and expected.get("hayabusa_minimum_alerts") is not None:
        checks.append(Check("hayabusa-completes", DETECTION_DONE, "missing", FAIL))
    if detection is not None:
        checks.append(
            Check(
                "hayabusa-completes",
                DETECTION_DONE,
                detection.get("status"),
                PASS
                if detection.get("status") == DETECTION_DONE and not detection.get("error")
                else FAIL,
                str(detection.get("error") or ""),
            )
        )
        wanted = expected.get("hayabusa_minimum_alerts")
        alerts = int(detection.get("total", 0))
        checks.append(
            Check(
                "hayabusa-alerts",
                f">= {wanted}",
                alerts,
                PASS
                if wanted is not None and alerts >= wanted
                else (INFO if wanted is None else FAIL),
                detection.get("error", ""),
            )
        )
        nodes = int(detection.get("graph_nodes", 0))
        checks.append(
            Check(
                "attack-graph",
                ">= 1 node",
                nodes,
                PASS if nodes >= 1 else FAIL,
                "the findings are drawn",
            )
        )
        techniques = int(detection.get("layer_techniques", 0))
        checks.append(
            Check(
                "navigator-layer",
                ">= 1 technique",
                techniques,
                PASS if techniques >= 1 else FAIL,
                "the ATT&CK layer reaches the analyst as content, not as a path in the container",
            )
        )
    return checks


def run_detection(base: str, case_id: str) -> dict:
    """The analyst's Hayabusa run over the case, then the attack graph it feeds."""
    started = request(
        base,
        "POST",
        f"/api/cases/{case_id}/tasks",
        data={"kind": "detect", "params": {"min_level": "low"}},
    )
    deadline = time.monotonic() + 900
    state = {}
    while time.monotonic() < deadline:
        state = request(base, "GET", f"/api/tasks/{started['job']}")
        if state.get("status") not in ("running", "pending", "queued"):
            break
        time.sleep(2)
    result = state.get("result") or {}
    out = {
        "total": result.get("total", 0),
        "status": state.get("status"),
        "error": state.get("error") or "",
    }
    if out["status"] != DETECTION_DONE and not out["error"]:
        out["error"] = "Detection did not complete"
    if not out["error"]:
        graph = request(base, "GET", f"/api/cases/{case_id}/graph")
        out["graph_nodes"] = len(graph.get("nodes", []))
        layer = request(base, "GET", f"/api/cases/{case_id}/graph?navigator=true")
        out["layer_techniques"] = len((layer.get("layer") or {}).get("techniques") or [])
    return out


def check_shellbags(expected: dict, observed: dict) -> list[Check]:
    want = expected.get("shellbags")
    got = sum(item["rows"] for item in observed["analyses"])
    return (
        []
        if want is None
        else [
            Check(
                "shellbags",
                want,
                got,
                PASS if got == want else FAIL,
                "Fireblade's own Shellbags host, published into the image, reads the hive",
            )
        ]
    )


# One scenario per source, as the pack's own guide asks: the extracted folder and its archive are the
# same collection, and importing both reads every row twice.
SCENARIOS = [
    ("catscale-folder", "02-Linux-CatScale/01-Dossier-extrait", check_catscale, False),
    ("catscale-archive", "02-Linux-CatScale/02-Archive", check_catscale, False),
    ("volume", "02-Linux-CatScale/03-Volume", check_volume, False),
    ("exports", "03-Exports", check_exports, False),
    ("windows-evtx", "01-Windows/01-Collecte-principale/EvtxECmd", check_evtx, True),
    ("windows-shellbags", "01-Windows/02-Shellbags", check_shellbags, True),
    ("windows-webcache", "01-Windows/03-WebCache", check_webcache, True),
]

# A deliberately partial qualification pack can declare just a subset of
# scenarios. Missing data for a scenario it *does* declare is not a skip.
EXPECTED_KEYS = {
    "catscale-folder": ("catscale",),
    "catscale-archive": ("catscale",),
    "volume": ("volume_rows",),
    "exports": ("exports_rows",),
    "windows-evtx": ("evtx_events", "hayabusa_minimum_alerts"),
    "windows-shellbags": ("shellbags",),
    "windows-webcache": ("webcache_rows_including_metadata",),
}


def count_files(source: Path) -> int:
    return sum(1 for path in source.rglob("*") if path.is_file())


def load_expected(pack: Path) -> dict:
    direct = pack / "RESULTATS-ATTENDUS.json"
    if direct.is_file():
        return json.loads(direct.read_text(encoding="utf-8"))
    candidates = sorted(path for path in pack.rglob("RESULTATS-ATTENDUS.json") if path.is_file())
    if len(candidates) > 1:
        raise ValueError("Several expected-results manifests in the pack")
    return json.loads(candidates[0].read_text(encoding="utf-8")) if candidates else {}


def expected_problem(expected):
    known = {key for keys in EXPECTED_KEYS.values() for key in keys}
    if not isinstance(expected, dict) or not (known & expected.keys()):
        return "No expected scenario declared in the pack."
    for scenario, keys in EXPECTED_KEYS.items():
        if not any(key in expected for key in keys):
            continue
        for key in keys:
            if key not in expected or expected[key] is None:
                return f"Missing expected result {key} for {scenario}."
            value = expected[key]
            if key == "catscale":
                if (
                    not isinstance(value, dict)
                    or type(value.get("rows")) is not int
                    or value["rows"] < 0
                ):
                    return "Invalid CatScale expected total."
                families = value.get("families")
                if (
                    not isinstance(families, dict)
                    or not families
                    or any(type(n) is not int or n < 0 for n in families.values())
                ):
                    return "Missing or invalid CatScale family counts."
                if sum(families.values()) != value["rows"]:
                    return "CatScale expected total differs from family counts."
            elif type(value) is not int or value < 0:
                return f"Invalid expected count {key}."
    return ""


def upload(base: str, path: str, name: str, content: bytes, fields: dict | None = None):
    """A file sent the way the browser's dialog sends it (multipart), the answer read as JSON."""
    boundary = uuid.uuid4().hex
    parts = []
    for key, value in (fields or {}).items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
        )
    parts.append(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
            "Content-Type: text/csv\r\n\r\n"
        ).encode()
        + content
        + f"\r\n--{boundary}--\r\n".encode()
    )
    call = urllib.request.Request(
        base + path,
        data=b"".join(parts),
        method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urllib.request.urlopen(call, timeout=120) as answer:
            return json.loads(answer.read().decode("utf-8") or "null")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"POST {path}: {exc.code} {exc.read().decode('utf-8', 'replace')[:300]}"
        ) from exc


def dialog_import(base: str) -> dict:
    """The analyst's own way in: a file chosen in the dialog, previewed, then imported.

    The other scenarios import a folder by path; this one goes through the upload routes, which
    is how a CSV reached the Host in 0.8.2 and failed there (the profile detection could not
    read a folder of the user's profile inside the container).
    """
    started = time.monotonic()
    case = request(
        base, "POST", "/api/cases", data={"name": "Recette dialog", "environment": "windows"}
    )
    content = b"Time,Host,User\n2026-11-01T10:00:00Z,PC01,alice\n2026-11-01T10:05:00Z,PC02,bob\n"
    checks = []
    try:
        preview = upload(base, f"/api/cases/{case['id']}/preview-upload", "events.csv", content)
        columns = [column["name"] for column in preview.get("columns", [])]
        checks.append(
            Check(
                "dialog-preview",
                ["Time", "Host", "User"],
                columns,
                PASS if columns == ["Time", "Host", "User"] else FAIL,
            )
        )
        # Confirming the preview imports the bytes the preview already stored.
        import_pack(base, case["id"], preview["path"], "files")
        observed = observe(base, case["id"])
        rows = sum(item["rows"] for item in observed["analyses"] if item["label"] == "events.csv")
        checks.append(Check("dialog-rows", 2, rows, PASS if rows == 2 else FAIL))
    except RuntimeError as exc:
        checks.append(Check("dialog-import", "works", "refused", FAIL, str(exc)[:300]))
    return {
        "scenario": "dialog-import",
        "source": "(uploaded)",
        "windows": False,
        "seconds": round(time.monotonic() - started, 1),
        "statuses": {},
        "analyses": [],
        "checks": [asdict(item) for item in checks],
    }


def run(args) -> dict:
    pack = Path(args.pack).resolve()
    try:
        expected = load_expected(pack)
        manifest_problem = expected_problem(expected)
    except (OSError, ValueError) as error:
        expected = {}
        manifest_problem = f"Invalid expected-results manifest: {error}"

    def failure(name, source, check, note, *, windows=False):
        return {
            "scenario": name,
            "source": source,
            "windows": windows,
            "seconds": 0,
            "statuses": {},
            "analyses": [],
            "checks": [asdict(Check(check, "present", "missing", FAIL, note))],
        }

    if manifest_problem:
        return {
            "pack": str(pack),
            "image": args.image or "",
            "expected": expected,
            "scenarios": [
                failure(
                    "pack-manifest",
                    str(pack),
                    "expected-results",
                    manifest_problem,
                )
            ],
        }

    def against(base: str, server_pack: str) -> list[dict]:
        wait_for(base)
        scenarios = []
        for name, subpath, checker, windows_only in SCENARIOS:
            source = pack / subpath
            required = any(expected.get(key) is not None for key in EXPECTED_KEYS[name])
            files_in_source = count_files(source) if source.is_dir() else 0
            if not files_in_source:
                if required:
                    scenarios.append(
                        failure(
                            name,
                            subpath,
                            "scenario-input",
                            "Declared pack scenario has no input files.",
                            windows=windows_only,
                        )
                    )
                continue
            case = request(
                base,
                "POST",
                "/api/cases",
                data={"name": "Recette " + name, "environment": "windows"},
            )
            started = time.monotonic()
            job = import_pack(base, case["id"], f"{server_pack}/{subpath}")
            observed = observe(base, case["id"])
            if name == "windows-evtx":
                observed["detection"] = run_detection(base, case["id"])
            checks = base_checks(
                observed,
                files_in_source,
                job,
                pinned_dirty_hive=name == "windows-shellbags" and expected.get("shellbags") == 523,
            ) + checker(expected, observed)
            if not required:
                checks.append(Check("expected-results", "declared counts", "absent", INFO))
            scenarios.append(
                {
                    "scenario": name,
                    "source": subpath,
                    "windows": windows_only,
                    "seconds": round(time.monotonic() - started, 1),
                    "statuses": observed["statuses"],
                    "analyses": [
                        f"{item['label']} ({item['rows']})" for item in observed["analyses"]
                    ],
                    "checks": [asdict(item) for item in checks],
                }
            )
        scenarios.append(dialog_import(base))
        return scenarios

    if args.url:
        scenarios = against(args.url.rstrip("/"), args.server_pack or str(pack))
    else:
        with Container(args.image, pack) as base:
            scenarios = against(base, "/pack")
    return {
        "pack": str(pack),
        "image": args.image or "",
        "expected": expected,
        "scenarios": scenarios,
    }


def verdict(result: dict, strict: bool) -> int:
    """0 when the run stands. A failed check always fails it; --strict also fails an unpinned
    difference. A documented limit of the Linux edition never does."""
    failing = {FAIL, INFO} if strict else {FAIL}
    return int(
        not result["scenarios"]
        or any(
            item["verdict"] in failing
            for scenario in result["scenarios"]
            for item in scenario["checks"]
        )
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--pack", required=True, help="the unpacked test pack")
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--image", help="start this image with docker and test it")
    where.add_argument("--url", help="test a service that is already running")
    parser.add_argument("--server-pack", help="with --url: the pack's path as the service sees it")
    parser.add_argument("--report", help="write the JSON report here")
    parser.add_argument(
        "--strict", action="store_true", help="every measured difference fails the run"
    )
    args = parser.parse_args(argv)
    result = run(args)
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(
            json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    for scenario in result["scenarios"]:
        print(
            f"\n{scenario['scenario']}: {len(scenario['analyses'])} analyses in {scenario['seconds']} s, "
            f"files {scenario['statuses']}"
        )
        for item in scenario["checks"]:
            print(
                f"  {item['verdict']:<11} {item['name']:<36} expected {item['expected']!s:<14} got {item['actual']}"
            )
    code = verdict(result, args.strict)
    print("\nRECETTE", "FAILED" if code else "OK")
    return code


if __name__ == "__main__":
    sys.exit(main())
