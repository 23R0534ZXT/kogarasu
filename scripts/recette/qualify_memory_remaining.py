"""Verify defensive artifact results on the public Windows fixture."""

import argparse
import csv
import hashlib
import io
import json
import subprocess
import time
from pathlib import Path
from urllib.parse import quote, urlencode

from scripts.recette.host_memory import ACTIVE, Host, require, sha256, verify_receipt

WINDOWS_IMAGE = "ghcr.io/23r0534zxt/kogarasu:0.17.0-r1"
TCPIP_GUID = "822833E2F09280241D136E5E1F087784"
EXPECTED_COUNTS = {
    "Info": 24,
    "NetScan": 108,
    "Modules": 176,
    "DriverScan": 71,
    "HiveList": 24,
    "HiveScan": 24,
    "PsXView": 227,
    "GetServiceSIDs": 189,
    "UserAssist": 37,
    "FileScan": 392,
}
WINDOWS_OTHER = (
    "NetStat",
    "GetSIDs",
    "WindowStations",
    "DeskScan",
    "Desktops",
    "Windows",
    "ADS",
    "ResidentData",
)


def convert_tcpip(work):
    output = work / "tcpip-symbol"
    output.mkdir(mode=0o777)
    output.chmod(0o777)
    hint = {"kind": "windows-pdb", "database": "tcpip.pdb", "guid": TCPIP_GUID, "age": 1}
    converter = """
import json
import sys
from pathlib import Path
from kogarasu_volweb_worker.symbols import convert_pdb

result = convert_pdb(Path('/input.pdb'), json.loads(sys.argv[1]), Path('/output'))
(Path('/output') / result['file']).chmod(0o644)
Path('/output/manifest.json').write_text(json.dumps(result))
"""
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--user",
            "10001",
            "--mount",
            f"type=bind,src={work / 'tcpip.pdb'},dst=/input.pdb,readonly",
            "--mount",
            f"type=bind,src={output},dst=/output",
            "--entrypoint",
            "/opt/kogarasu/volweb-worker/bin/python",
            WINDOWS_IMAGE,
            "-c",
            converter,
            json.dumps(hint),
        ],
        check=True,
        timeout=200,
    )
    receipt = json.loads((output / "manifest.json").read_text())
    path = output / receipt["file"]
    digest = sha256(path)
    require(receipt["hint"] == hint and receipt["sha256"] == digest, "Wrong TCP/IP ISF")
    return path, digest


def submit(host, memory, source, plugins):
    started = time.monotonic()
    run = host.json(
        "POST",
        memory + "/runs",
        expected=202,
        body={"source_id": source, "plugins": plugins, "options": {"timeout": 150}},
    )
    path = f"{memory}/runs/{run['id']}"
    while time.monotonic() - started < 1500:
        run = host.json("GET", path)
        if run["status"] not in ACTIVE:
            return path, run
        time.sleep(2)
    raise RuntimeError("The defensive batch exceeded the recipe deadline")


def check_results(host, case, run_path, run):
    receipts, network = {}, {}
    for result in run["results"]:
        identifier = result["plugin_id"]
        title = identifier.rsplit(".", 1)[-1]
        status = result["status"]
        receipt = {"status": status, "count": result["row_count"]}
        if status in {"complete", "empty"} and result.get("sha256"):
            url = f"{run_path}/results/{quote(identifier, safe='')}/download?attempt={result['attempt']}"
            raw = host.request("GET", url)
            receipt["sha256"] = hashlib.sha256(raw).hexdigest()
            require(receipt["sha256"] == result["sha256"], f"{title}: export checksum mismatch")
            rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8"), newline="")))
            require(len(rows) == result["row_count"], f"{title}: export row count mismatch")
            if status == "complete":
                path = f"/api/cases/{case}/analyses/{result['analysis_index']}/rows"
                query = urlencode({"recorded_path": result["recorded_path"], "limit": 50})
                grid = host.json("GET", f"{path}?{query}")
                require(
                    grid["total"] == len(rows) and len(grid["rows"]) == min(50, len(rows)),
                    f"{title}: grid differs from export",
                )
                receipt["grid"] = True
            if title in {"NetScan", "NetStat"}:
                columns = (
                    "Proto",
                    "LocalAddr",
                    "LocalPort",
                    "ForeignAddr",
                    "ForeignPort",
                    "State",
                    "PID",
                )
                network[title] = {tuple(row[key] for key in columns) for row in rows}
        elif status != "empty":
            receipt["error"] = result.get("error")
        receipts[title] = receipt
        print(json.dumps({title: receipt}), flush=True)
    return receipts, network


def windows(work, initial, report):
    host = Host("http://127.0.0.1:8080", timeout=60)
    data = json.loads(initial.read_text())
    case = data["case_id"]
    memory = f"/api/cases/{case}/memory"
    source = host.json("GET", memory)["sources"][0]["id"]
    path, digest = convert_tcpip(work)
    query = urlencode({"name": f"tcpip-{TCPIP_GUID}-1.json", "os": "windows"})
    with path.open("rb") as stream:
        imported = host.json(
            "POST",
            f"{memory}/symbols?{query}",
            expected=201,
            binary=stream,
            size=path.stat().st_size,
        )
    verify_receipt(imported, "windows", path.stat().st_size, digest)

    entries = host.json("GET", memory + "/catalog?os=windows")["plugins"]
    catalog = {entry["id"].rsplit(".", 1)[-1]: entry for entry in entries}
    plugins = [
        {"id": catalog[name]["id"], "parameters": {}}
        for name in (*EXPECTED_COUNTS, *WINDOWS_OTHER)
        if name in catalog and catalog[name]["analysis_available"]
    ]
    require(
        any(item["id"].endswith(".NetStat") for item in plugins),
        "NetStat is absent from the catalog",
    )
    run_path, run = submit(host, memory, source, plugins)
    print(
        json.dumps({"run_status": run["status"], "result_count": len(run["results"])}), flush=True
    )
    results, network = check_results(host, case, run_path, run)

    overlap = network.get("NetScan", set()) & network.get("NetStat", set())
    summary = {
        "tcpip": imported,
        "plugins": results,
        "shared_network_tuples": len(overlap),
        "shared_established_tcp": sum(
            row[0].startswith("TCP") and row[5] == "ESTABLISHED" for row in overlap
        ),
    }
    report.write_text(json.dumps(summary, indent=2) + "\n")
    print(
        json.dumps({key: value for key, value in summary.items() if key != "plugins"}), flush=True
    )
    require(
        summary["shared_established_tcp"] > 0,
        "NetStat did not reproduce an established NetScan TCP endpoint",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--initial", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    windows(args.work, args.initial, args.report)


if __name__ == "__main__":
    main()
