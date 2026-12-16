"""Compare full process-list and tree runs on one SSD-backed Debian capture."""

import argparse
import csv
import hashlib
import io
import json
import os
import subprocess
import time
from pathlib import Path

from scripts.recette.host_memory import Host, choose_symbol, require, sha256, upload_capture
from scripts.recette.qualify_memory_remaining import submit
from scripts.recette.qualify_memory_ssd import LINUX_ISF_SHA, capture_guest
from scripts.recette.qualify_volweb_compose import (
    add_volweb_evidence,
    open_volweb,
    volweb_analyse,
)

PLUGINS = (
    "volatility3.plugins.linux.pslist.PsList",
    "volatility3.plugins.linux.pstree.PsTree",
)


def fingerprint(rows, witnesses, *, tree):
    keys = sorted((int(row["PID"]), int(row["PPID"]) if tree else 0) for row in rows)
    require(set(witnesses) <= {key[0] for key in keys}, "Missing live process witness")
    digest = hashlib.sha256(json.dumps(keys, separators=(",", ":")).encode()).hexdigest()
    return {"rows": len(keys), "pid_sha256": digest}


def host_analyse(host, memory, source, witnesses):
    started = time.monotonic()
    path, run = submit(host, memory, source, [{"id": name} for name in PLUGINS])
    require(run["status"] == "complete", f"Host analysis {run['status']}")
    fingerprints = {}
    for index, plugin in enumerate(PLUGINS):
        result = next(item for item in run["results"] if item["plugin_id"] == plugin)
        require(result["status"] == "complete", f"Host {plugin} status {result['status']}")
        raw = host.request("GET", f"{path}/results/{plugin}/download?attempt={result['attempt']}")
        require(hashlib.sha256(raw).hexdigest() == result["sha256"], "Host CSV digest mismatch")
        rows = csv.DictReader(io.StringIO(raw.decode("utf-8"), newline=""))
        fingerprints[plugin] = fingerprint(rows, witnesses, tree=bool(index))
    return fingerprints, time.monotonic() - started


def cold_runner_cache():
    require(
        os.environ.get("GITHUB_ACTIONS") == "true", "The cache probe requires an isolated CI runner"
    )
    subprocess.run(["sudo", "sh", "-c", "sync && echo 3 > /proc/sys/vm/drop_caches"], check=True)


def qualify(args):
    capture, proof = capture_guest(args.fixtures, args.kernel, args.initrd)
    capture.chmod(0o444)
    digest = sha256(capture)
    witnesses = proof["witness_pids"]
    session = args.session.read_text().strip()
    volweb = open_volweb(os.environ["VOLWEB_RECIPE_PASS"])
    evidence = add_volweb_evidence(volweb, capture)
    host = Host("http://127.0.0.1:8080", timeout=60)
    case = host.json("POST", "/api/cases", body={"name": "Debian 8-GiB recipe"})["id"]
    memory = f"/api/cases/{case}/memory"
    require(sha256(args.symbol) == LINUX_ISF_SHA, "Wrong exact Debian ISF")
    choose_symbol(host, memory, args.symbol, "linux", LINUX_ISF_SHA)
    started = time.monotonic()
    source = upload_capture(host, memory, capture, "linux", digest, {})
    report = {
        "capture_bytes": capture.stat().st_size,
        "capture_sha256": digest,
        "witness_pids": witnesses,
        "host_verified_import_s": time.monotonic() - started,
        "runs": [],
    }
    print(json.dumps(report), flush=True)

    for index in range(3):
        if index == 0:
            cold_runner_cache()
        outputs, elapsed, notifications = volweb_analyse(volweb, evidence, session, list(PLUGINS))
        volweb_rows = {
            plugin: fingerprint(outputs[plugin], witnesses, tree=bool(number))
            for number, plugin in enumerate(PLUGINS)
        }
        report["runs"].append(
            {
                "app": "VolWeb",
                "cache": "cold" if index == 0 else "warm",
                "seconds": elapsed,
                "result": volweb_rows,
                "notifications": notifications,
            }
        )
        print(json.dumps(report["runs"][-1]), flush=True)
    for index in range(3):
        if index == 0:
            cold_runner_cache()
        rows, elapsed = host_analyse(host, memory, source["id"], witnesses)
        report["runs"].append(
            {
                "app": "Kogarasu",
                "cache": "cold" if index == 0 else "warm",
                "seconds": elapsed,
                "result": rows,
            }
        )
        print(json.dumps(report["runs"][-1]), flush=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    require(
        all(run["result"] == report["runs"][0]["result"] for run in report["runs"]),
        "Process and parent fingerprints differ between runs",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("fixtures", "kernel", "initrd", "symbol", "session", "report"):
        parser.add_argument("--" + argument, type=Path, required=True)
    qualify(parser.parse_args())


if __name__ == "__main__":
    main()
