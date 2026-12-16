"""Qualify the published Host against a clean guest capture or the public Windows dump."""

import argparse
import csv
import hashlib
import http.client
import io
import json
import re
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

from scripts.recette.host_memory import (
    ACTIVE,
    FIXTURES,
    ORACLES,
    Host,
    choose_symbol,
    require,
    sha256,
    upload_capture,
    verify_publication,
)
from scripts.recette.host_memory_latency import summarize, valid_grid

KERNEL_SHA = "14159c607ad9762133db41e479dafecde1d6a5fe715a8d65d292a3262e4b6bed"
LINUX_ISF_SHA = "14433e131ad7acd06cbb288c2765f198fa0837c34c8db14bf0eafe2b4e70a566"
GUEST_MEMORY = 8 * 1024**3


def qmp(stream, command, **arguments):
    stream.write((json.dumps({"execute": command, "arguments": arguments}) + "\n").encode())
    stream.flush()
    while line := stream.readline():
        message = json.loads(line)
        if "error" in message:
            raise RuntimeError(f"QMP {command} failed: {message['error']}")
        if "return" in message:
            return message["return"]
    raise RuntimeError(f"QMP closed before replying to {command}")


def capture_guest(work, kernel, initrd):
    require(sha256(kernel) == KERNEL_SHA, "Unexpected test kernel")
    capture = work / "debian-8gib.elf"
    serial = work / "guest-serial.log"
    monitor = work / "memory.qmp"
    command = [
        "qemu-system-x86_64",
        "-machine",
        "q35",
        "-accel",
        "tcg,thread=multi",
        "-cpu",
        "max,la57=off",
        "-smp",
        "2",
        "-m",
        "8192",
        "-kernel",
        str(kernel),
        "-initrd",
        str(initrd),
        "-append",
        "console=ttyS0 rdinit=/init loglevel=4 panic=10",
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
    with (work / "qemu.log").open("wb") as errors:
        process = subprocess.Popen(command, stdout=errors, stderr=errors)
        try:
            deadline = time.monotonic() + 180
            while process.poll() is None and time.monotonic() < deadline:
                if serial.exists() and "KOGARASU_CAPTURE_READY" in serial.read_text(
                    errors="replace"
                ):
                    break
                time.sleep(0.5)
            else:
                raise RuntimeError(
                    f"Guest did not boot: {serial.read_text(errors='replace') if serial.exists() else process.poll()}"
                )
            log = serial.read_text(errors="replace")
            witnesses = [1, *map(int, re.findall(r"KOGARASU_WITNESS (\d+) sleep", log))]
            require(
                len(set(witnesses)) == 3 and "6.12.117+deb13-amd64" in log,
                "Missing guest witnesses",
            )
            with socket.socket(socket.AF_UNIX) as connection:
                connection.settimeout(180)
                connection.connect(str(monitor))
                with connection.makefile("rwb") as stream:
                    require("QMP" in json.loads(stream.readline()), "Invalid QMP greeting")
                    qmp(stream, "qmp_capabilities")
                    qmp(stream, "stop")
                    require(
                        qmp(stream, "query-status")["status"] == "paused", "Guest still running"
                    )
                    qmp(stream, "dump-guest-memory", paging=False, protocol=f"file:{capture}")
                    progress = qmp(stream, "query-dump")
                    require(
                        progress["status"] == "completed"
                        and progress["completed"] == progress["total"],
                        "Incomplete hardware memory acquisition",
                    )
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
    size = capture.stat().st_size
    with capture.open("rb") as stream:
        elf = struct.unpack("<16sHHIQQQIHHHHHH", stream.read(64))
        require(
            elf[0][:6] == b"\x7fELF\x02\x01" and elf[1:3] == (4, 62), "Expected an ELF64 RAM core"
        )
        require(elf[9] == 56 and 0 < elf[10] < 1024, "Invalid ELF program header table")
        stream.seek(elf[5])
        segments = []
        for _ in range(elf[10]):
            kind, _, offset, _, physical, filesz, memsz, _ = struct.unpack(
                "<IIQQQQQQ", stream.read(56)
            )
            if kind == 1:
                require(
                    0 < filesz == memsz and offset + filesz <= size, "Incomplete ELF memory segment"
                )
                segments.append({"physical": physical, "bytes": filesz})
    require(
        size >= GUEST_MEMORY and progress["total"] >= GUEST_MEMORY, "Acquisition is below 8 GiB"
    )
    return capture, {
        "size": size,
        "allocated_bytes": capture.stat().st_blocks * 512,
        "guest_ram_bytes": GUEST_MEMORY,
        "witness_pids": witnesses,
        "qmp": progress,
        "segments": segments,
        "kernel_sha256": KERNEL_SHA,
    }


def run_plugin(host, memory, source, plugin):
    started = time.monotonic()
    run = host.json(
        "POST",
        memory + "/runs",
        expected=202,
        body={"source_id": source, "plugins": [{"id": plugin}], "options": {"timeout": 300}},
    )
    path = f"{memory}/runs/{run['id']}"
    while time.monotonic() - started < 900:
        run = host.json("GET", path)
        if run["status"] not in ACTIVE:
            require(
                run["status"] == "complete",
                f"Run {run['status']}: {run.get('symbol_resolution')} {run.get('error')} "
                f"{[(item['status'], item.get('message')) for item in run['results']]}",
            )
            return path, run, round(time.monotonic() - started, 3)
        time.sleep(1)
    raise RuntimeError("The PsList run exceeded the test deadline")


def check_run(host, case, path, run, plugin, family, witnesses):
    if family == "windows":
        _, _, rows, pids = FIXTURES[family]
        _, _, digest, pivot = ORACLES[family]
    else:
        [result] = run["results"]
        url = f"{path}/results/{plugin}/download?attempt={result['attempt']}"
        output = host.request("GET", url)
        entries = list(csv.DictReader(io.StringIO(output.decode("utf-8"), newline="")))
        seen = {int(row["PID"]): row for row in entries}
        require(all(pid in seen for pid in witnesses), "PsList lost a guest witness")
        require(
            all("sleep" in str(seen[pid]) for pid in witnesses[1:]), "Wrong guest witness image"
        )
        rows, pivot = len(entries), witnesses[1]
        pids = hashlib.sha256(json.dumps(sorted(seen), separators=(",", ":")).encode()).hexdigest()
        digest = hashlib.sha256(output).hexdigest()
    timings = {}
    receipt = verify_publication(host, case, run, path, plugin, rows, pids, digest, pivot, timings)
    receipt["timings"] = timings
    receipt["recorded_path"] = run["results"][0]["recorded_path"]
    return receipt


def probe_health_and_grid(host, case, result, stop, readings):
    query = urlencode({"limit": 50, "recorded_path": result["recorded_path"]})
    grid = f"/api/cases/{case}/analyses/{result['analysis_index']}/rows?{query}"
    while not stop.is_set():
        for label, path in [("health", "/health"), ("grid", grid)]:
            started = time.monotonic()
            try:
                response = host.json("GET", path, timeout=5)
                healthy = (
                    response["status"] == "ok"
                    if label == "health"
                    else valid_grid(response, result["recorded_path"], result["rows"])
                )
                status = "success" if healthy else "error"
            except TimeoutError:
                status = "timeout"
            except (OSError, ValueError):
                status = "error"
            readings[label].append((status, time.monotonic() - started))
        stop.wait(0.25)


def exercise_upload_recovery(host, upload, offset, block):
    connection = http.client.HTTPConnection(host.url.hostname, host.url.port, timeout=5)
    try:
        connection.putrequest("PUT", f"{upload}/chunks/{offset}")
        connection.putheader("Content-Type", "application/octet-stream")
        connection.putheader("Content-Length", str(len(block)))
        connection.endheaders()
        connection.send(block[: len(block) // 2])
        connection.sock.shutdown(socket.SHUT_WR)
        try:
            require(connection.getresponse().status == 400, "Partial chunk was accepted")
        except http.client.RemoteDisconnected:
            pass
    finally:
        connection.close()
    status = host.json("GET", upload)
    require(status["offset"] == offset, "Disconnected chunk advanced the confirmed offset")
    wrong = host.json("PUT", f"{upload}/chunks/{offset - 1}", binary=b"x", expected=409)
    require(
        wrong["detail"]["expected_offset"] == offset, "Conflict did not return the resume offset"
    )
    print(json.dumps({"transfer_resumed_at": offset, "wrong_offset_status": 409}), flush=True)


def check_space_guard(host, memory):
    body = {"name": "disk-space-guard.raw", "os": "linux", "size": 4 * 1024**4}
    rejection = host.json("POST", memory + "/uploads", expected=400, body=body)
    require("lacks space" in rejection["detail"], "Oversized upload did not hit the space guard")
    require(not host.json("GET", memory)["sources"], "Disk-space rejection published a source")
    return {"status": 400, "bytes_requested": body["size"], "source_published": False}


def exercise_concurrent_import_and_cancel(host, case, source, plugin):
    memory = f"/api/cases/{case}/memory"
    run = host.json(
        "POST",
        memory + "/runs",
        expected=202,
        body={"source_id": source, "plugins": [{"id": plugin}], "options": {"timeout": 300}},
    )
    path = f"{memory}/runs/{run['id']}"
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        processes = subprocess.check_output(["docker", "top", "kogarasu", "-eo", "pid,args"], text=True)
        if "kogarasu_volweb_worker run --request" in processes:
            break
        time.sleep(0.1)
    else:
        raise RuntimeError("The cancel scenario did not observe a running memory worker")

    payload = (
        b'--KogarasuRecipe\r\nContent-Disposition: form-data; name="file"; '
        b'filename="ordinary-evidence.csv"\r\nContent-Type: text/csv\r\n\r\n'
        b"Hostname,Event\nLAB,Verification\n\r\n--KogarasuRecipe--\r\n"
    )
    connection = http.client.HTTPConnection(host.url.hostname, host.url.port, timeout=5)
    started = time.monotonic()
    try:
        connection.request(
            "POST",
            f"/api/cases/{case}/upload",
            payload,
            {"Content-Type": "multipart/form-data; boundary=KogarasuRecipe"},
        )
        response = connection.getresponse()
        require(response.status == 200, "Ordinary evidence import failed during memory analysis")
        response.read()
    finally:
        connection.close()
    imported_s = time.monotonic() - started
    require(host.json("GET", path)["status"] == "running", "The CSV import did not overlap the run")

    started = time.monotonic()
    host.json("POST", path + "/cancel")
    while time.monotonic() - started < 10:
        snapshot = host.json("GET", path, timeout=2)
        processes = subprocess.check_output(["docker", "top", "kogarasu", "-eo", "pid,args"], text=True)
        if (
            snapshot["status"] == "cancelled"
            and "kogarasu_volweb_worker run --request" not in processes
        ):
            require(
                not (snapshot["results"] or snapshot["files"]),
                "Cancelled run published incomplete outputs",
            )
            return {"ordinary_csv_import_s": imported_s, "cancel_s": time.monotonic() - started}
        time.sleep(0.1)
    raise RuntimeError("Cancellation did not release the worker within ten seconds")


def qualify(args):
    host = Host("http://127.0.0.1:8080", timeout=60)
    if args.family == "linux":
        capture, report = capture_guest(args.work, args.kernel, args.initrd)
    else:
        capture, report = args.work / FIXTURES["windows"][0], {}
    digest = sha256(capture)
    if args.family == "windows":
        require(digest == FIXTURES["windows"][1], "The public Windows acquisition has changed")
    report.update(family=args.family, sha256=digest, capture_bytes=capture.stat().st_size)
    print(json.dumps({"capture": report}), flush=True)

    case = host.json("POST", "/api/cases", body={"name": "Memory qualification"})["id"]
    report["case_id"] = case
    memory = f"/api/cases/{case}/memory"
    require(not host.json("GET", memory)["symbols"], "Case started with symbols")
    if args.family == "linux":
        require(sha256(args.symbol) == LINUX_ISF_SHA, "Unexpected Debian ISF")
        report["symbols"] = choose_symbol(host, memory, args.symbol, "linux", LINUX_ISF_SHA)
    started = time.monotonic()
    if args.exercise_transfers:
        report["disk_space_guard"] = check_space_guard(host, memory)
    source = upload_capture(
        host,
        memory,
        capture,
        args.family,
        digest,
        report,
        after_first_chunk=(lambda *values: exercise_upload_recovery(host, *values))
        if args.exercise_transfers
        else None,
    )
    report["transfer_s"] = round(time.monotonic() - started, 3)
    print(
        json.dumps({"upload_bytes": source["size"], "upload_s": report["transfer_s"]}), flush=True
    )

    plugin = f"volatility3.plugins.{args.family}.pslist.PsList"
    report["runs"] = []
    for _ in range(1 if args.family == "windows" else 3):
        stop, readings, probe = threading.Event(), {"health": [], "grid": []}, None
        if report["runs"]:
            probe = threading.Thread(
                target=probe_health_and_grid,
                args=(host, case, report["runs"][0], stop, readings),
                daemon=True,
            )
            probe.start()
        try:
            path, run, seconds = run_plugin(host, memory, source["id"], plugin)
        finally:
            stop.set()
            if probe is not None:
                probe.join(timeout=12)
        if args.family == "windows":
            resolution = run["symbol_resolution"]
            require(
                resolution["status"] == "resolved"
                and resolution["name"] == "ntkrnlmp-167FE94B5641C005AC3036212A01F8DC-1.json"
                and any(symbol["id"] == resolution["id"] for symbol in run["symbols"]),
                f"Expected automatic exact PDB conversion: {resolution}",
            )
            report["symbols"] = resolution
        receipt = check_run(
            host, case, path, run, plugin, args.family, report.get("witness_pids", [])
        )
        receipt["run_s"] = seconds
        if probe is not None:
            receipt["during_run"] = {name: summarize(samples) for name, samples in readings.items()}
        report["runs"].append(receipt)
        print(json.dumps({"run": receipt, "symbols": report["symbols"]}), flush=True)
    require(
        len({item["pids_sha256"] for item in report["runs"]}) == 1,
        "PID output changed between runs",
    )
    if args.exercise_transfers:
        report["load_controls"] = exercise_concurrent_import_and_cancel(
            host, case, source["id"], plugin
        )
        print(
            json.dumps(
                {
                    "load_controls": report["load_controls"],
                    "disk_space_guard": report["disk_space_guard"],
                }
            ),
            flush=True,
        )
    args.report.write_text(json.dumps(report, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("family", choices=["linux", "windows"])
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--kernel", type=Path)
    parser.add_argument("--initrd", type=Path)
    parser.add_argument("--symbol", type=Path)
    parser.add_argument("--exercise-transfers", action="store_true")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if args.family == "linux" and not all((args.kernel, args.initrd, args.symbol)):
        parser.error("Linux requires --kernel, --initrd and --symbol")
    qualify(args)


if __name__ == "__main__":
    main()
