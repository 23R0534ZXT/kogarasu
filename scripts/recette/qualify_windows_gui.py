"""Capture an isolated Windows desktop and verify its witness in the four GUI plugins."""

import argparse
import csv
import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path
from urllib.parse import quote, urlencode

from scripts.recette.host_memory import Host, require, sha256, upload_capture, verify_receipt
from scripts.recette.qualify_memory_remaining import WINDOWS_IMAGE, submit
from scripts.recette.qualify_memory_ssd import qmp

TITLE = "Kogarasu GUI witness"
GUIS = ("WindowStations", "DeskScan", "Desktops", "Windows")


def wait_for_witness(process, serial, deadline):
    next_message = time.monotonic() + 60
    while process.poll() is None and time.monotonic() < deadline:
        if serial.exists():
            for line in serial.read_text(errors="replace").splitlines():
                if line.startswith("KOGARASU_GUI_READY "):
                    witness = json.loads(line.split(" ", 1)[1])
                    require(
                        witness["title"] == TITLE
                        and witness["build"] == 19044
                        and witness["session"] > 0
                        and witness["pid"] > 0
                        and witness["station"].casefold() == "winsta0",
                        "Windows did not report the expected interactive window",
                    )
                    return witness
        if time.monotonic() >= next_message:
            print("Waiting for Windows setup and the first interactive logon", flush=True)
            next_message += 60
        time.sleep(2)
    raise RuntimeError(
        f"No interactive Windows witness before the boot deadline (QEMU exit {process.poll()})"
    )


def capture_guest(work, install_iso, answer_iso):
    serial = work / "guest-serial.log"
    monitor = work / "windows.qmp"
    screen = work / "guest-screen.ppm"
    disk = work / "windows.qcow2"
    capture = work / "interactive-win10.elf"
    require(not disk.exists() and not capture.exists(), "Use a fresh guest work directory")
    subprocess.run(["qemu-img", "create", "-f", "qcow2", str(disk), "40G"], check=True)
    kvm = os.access("/dev/kvm", os.R_OK | os.W_OK)
    command = [
        "qemu-system-x86_64",
        "-machine",
        "pc",
        "-accel",
        "kvm" if kvm else "tcg,thread=multi",
        "-cpu",
        "host" if kvm else "max,la57=off",
        "-smp",
        "4",
        "-m",
        "4096",
        "-drive",
        f"file={disk},format=qcow2,if=ide,index=0",
        "-drive",
        f"file={install_iso},media=cdrom,if=ide,index=2,readonly=on",
        "-drive",
        f"file={answer_iso},media=cdrom,if=ide,index=3,readonly=on",
        "-boot",
        "once=d,order=c,menu=off",
        "-vga",
        "std",
        "-nic",
        "none",
        "-display",
        "none",
        "-monitor",
        "none",
        "-serial",
        f"file:{serial}",
        "-qmp",
        f"unix:{monitor},server=on,wait=off",
    ]
    print(json.dumps({"guest_acceleration": "kvm" if kvm else "tcg"}), flush=True)
    with (work / "qemu.log").open("wb") as errors:
        process = subprocess.Popen(command, stdout=errors, stderr=errors)
        try:
            witness = wait_for_witness(process, serial, time.monotonic() + (900 if kvm else 1500))
            with socket.socket(socket.AF_UNIX) as connection:
                connection.settimeout(180)
                connection.connect(str(monitor))
                with connection.makefile("rwb") as stream:
                    require("QMP" in json.loads(stream.readline()), "Invalid QEMU monitor greeting")
                    qmp(stream, "qmp_capabilities")
                    qmp(stream, "stop")
                    require(
                        qmp(stream, "query-status")["status"] == "paused", "Guest is still running"
                    )
                    qmp(stream, "dump-guest-memory", paging=False, protocol=f"file:{capture}")
                    progress = qmp(stream, "query-dump")
                    require(
                        progress["status"] == "completed"
                        and progress["completed"] == progress["total"],
                        "Incomplete VM memory acquisition",
                    )
                    return capture, witness
        except (OSError, RuntimeError, ValueError):
            if process.poll() is None and monitor.exists():
                try:
                    with socket.socket(socket.AF_UNIX) as connection:
                        connection.settimeout(10)
                        connection.connect(str(monitor))
                        with connection.makefile("rwb") as stream:
                            stream.readline()
                            qmp(stream, "qmp_capabilities")
                            qmp(stream, "screendump", filename=str(screen))
                except (OSError, RuntimeError):
                    pass
            raise
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)


def exported_rows(host, path, result):
    plugin = result["plugin_id"]
    require(result["status"] == "complete", f"{plugin}: {result.get('error') or result['status']}")
    url = f"{path}/results/{quote(plugin, safe='')}/download?attempt={result['attempt']}"
    data = host.request("GET", url)
    digest = hashlib.sha256(data).hexdigest()
    rows = list(csv.DictReader(io.StringIO(data.decode("utf-8"), newline="")))
    require(
        digest == result["sha256"] and len(rows) == result["row_count"], "Export receipt differs"
    )
    return rows, digest


def find_witness(plugin, rows, witness):
    for row in rows:
        try:
            if plugin == "WindowStations":
                if (
                    row["Name"].casefold() == witness["station"].casefold()
                    and int(row["SessionId"]) == witness["session"]
                ):
                    return row
                continue
            station = row["Station"] if plugin == "Windows" else row["Window Station"]
            if (
                station.casefold() == witness["station"].casefold()
                and row["Desktop"].casefold() == witness["desktop"].casefold()
                and int(row["Session"]) == witness["session"]
                and int(row["PID"]) == witness["pid"]
                and row["Process"].casefold() == witness["process"].casefold()
                and (plugin != "Windows" or row["Window"] == witness["title"])
            ):
                return row
        except (TypeError, ValueError):
            continue
    return None


def symbol_worker(work, verb, source, request):
    output = work / verb
    output.mkdir()
    output.chmod(0o777)
    request_path = work / f"{verb}.json"
    inside_source = f"/input{source.suffix}"
    request_path.write_text(
        json.dumps(
            {
                "version": 1,
                "source_path": inside_source,
                "options": {"timeout": 180},
                **request,
            }
        )
    )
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
            f"type=bind,src={source},dst={inside_source},readonly",
            "--mount",
            f"type=bind,src={request_path},dst=/request.json,readonly",
            "--mount",
            f"type=bind,src={output},dst=/output",
            "--entrypoint",
            "/bin/sh",
            os.environ.get("KOGARASU_GUI_TEST_IMAGE", WINDOWS_IMAGE),
            "-ec",
            '/opt/kogarasu/volweb-worker/bin/python -m kogarasu_volweb_worker "$1" --request /request.json --output /output; chmod 644 /output/*',
            "worker",
            verb,
        ],
        check=True,
        timeout=220,
    )
    return output, json.loads((output / "manifest.json").read_text())


def import_exact_kernel(host, memory, capture, witness_pdb, report):
    _, probe = symbol_worker(capture.parent, "probe", capture, {"os": "windows"})
    report["symbol_probe"] = probe
    print(json.dumps({"symbol_probe": probe}), flush=True)
    database, guid, age = (witness_pdb[key] for key in ("database", "guid", "age"))
    require(
        database in {"ntkrnlmp.pdb", "ntoskrnl.pdb", "ntkrnlpa.pdb", "ntkrpamp.pdb"}
        and re.fullmatch(r"[0-9A-F]{32}", guid)
        and type(age) is int
        and 0 < age < 2**32,
        "Invalid kernel CodeView identity from the guest",
    )
    pdb = capture.parent / database
    subprocess.run(
        [
            "curl",
            "-fLSs",
            "--proto",
            "=https",
            "--proto-redir",
            "=https",
            "--retry",
            "3",
            "--max-time",
            "120",
            f"https://msdl.microsoft.com/download/symbols/{database}/{guid}{age:X}/{database}",
            "-o",
            str(pdb),
        ],
        check=True,
        timeout=150,
    )
    hint = {"kind": "windows-pdb", **witness_pdb}
    output, converted = symbol_worker(capture.parent, "convert-pdb", pdb, {"hint": hint})
    require(converted["hint"] == hint, "The converted PDB does not match the installed kernel")
    symbol = output / converted["file"]
    name = f"{Path(database).stem}-{guid}-{age}.json"
    query = urlencode({"name": name, "os": "windows"})
    with symbol.open("rb") as stream:
        imported = host.json(
            "POST",
            f"{memory}/symbols?{query}",
            expected=201,
            binary=stream,
            size=symbol.stat().st_size,
        )
    verify_receipt(imported, "windows", symbol.stat().st_size, sha256(symbol))
    require(imported["sha256"] == converted["sha256"], "The PDB changed during import")
    report["kernel_symbols"] = imported
    print(json.dumps({"exact_kernel_symbols": imported}), flush=True)


def qualify_gui(host, capture, witness, report):
    case = host.json("POST", "/api/cases", body={"name": "Interactive Windows GUI recipe"})["id"]
    memory = f"/api/cases/{case}/memory"
    digest = sha256(capture)
    print(
        json.dumps({"capture_bytes": capture.stat().st_size, "sha256": digest, "witness": witness}),
        flush=True,
    )
    source = upload_capture(host, memory, capture, "windows", digest, {})
    report.update({"capture_bytes": source["size"], "capture_sha256": digest, "witness": witness})
    import_exact_kernel(host, memory, capture, witness["pdb"], report)
    path, run = submit(
        host,
        memory,
        source["id"],
        [{"id": "volatility3.plugins.windows.pslist.PsList"}],
    )
    require(
        run["status"] == "complete",
        f"PsList preflight: {run['status']} {run.get('symbol_resolution')}",
    )
    [result] = run["results"]
    processes, _ = exported_rows(host, path, result)
    require(
        any(int(row["PID"]) == witness["pid"] for row in processes),
        "PsList lost the interactive process",
    )

    entries = host.json("GET", memory + "/catalog?os=windows")["plugins"]
    catalog = {item["id"].rsplit(".", 1)[-1]: item for item in entries}
    require(
        all(catalog[name]["analysis_available"] for name in GUIS), "A GUI plugin is unavailable"
    )
    path, run = submit(host, memory, source["id"], [{"id": catalog[name]["id"]} for name in GUIS])
    outputs = {}
    report["plugins"] = outputs
    for result in run["results"]:
        name = result["plugin_id"].rsplit(".", 1)[-1]
        receipt = {"status": result["status"], "rows": result["row_count"]}
        outputs[name] = receipt
        if result["status"] == "complete":
            rows, checksum = exported_rows(host, path, result)
            match = find_witness(name, rows, witness)
            search = urlencode({"recorded_path": result["recorded_path"], "limit": 50})
            grid = host.json(
                "GET", f"/api/cases/{case}/analyses/{result['analysis_index']}/rows?{search}"
            )
            require(
                grid["total"] == len(rows) and len(grid["rows"]) == min(50, len(rows)),
                "GUI grid differs from export",
            )
            receipt.update({"sha256": checksum, "witness": bool(match), "grid": True})
        elif result.get("error"):
            receipt["error"] = result["error"]
        print(json.dumps({name: receipt}), flush=True)
    require(set(outputs) == set(GUIS), "A GUI plugin result is absent")
    require(
        all(item.get("witness") and item.get("grid") for item in outputs.values()),
        "A GUI plugin did not reproduce the interactive witness",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("work", "install-iso", "answer-iso", "report"):
        parser.add_argument("--" + argument, type=Path, required=True)
    args = parser.parse_args()
    require(
        shutil.which("qemu-system-x86_64") is not None, "QEMU is required for the Windows guest"
    )
    capture, witness = capture_guest(args.work, args.install_iso, args.answer_iso)
    capture.chmod(0o444)
    report = {}
    try:
        qualify_gui(Host("http://127.0.0.1:8080", timeout=60), capture, witness, report)
    finally:
        args.report.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
