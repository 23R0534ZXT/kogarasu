#!/usr/bin/env python3
"""Verify Host ZIP, TAR and TAR.GZ acquisition with the public Linux capture."""

import argparse
import gzip
import json
import os
import shutil
import tarfile
import zipfile
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient
from httpx import HTTPStatusError

from fireblade.web.memory_sources import MemorySources
from fireblade.web.server import create_app
from scripts.recette.qualify_memory_fixtures import FIXTURES, sha256

FORMATS = ("zip", "tar", "tar.gz")
MIN_FREE_BYTES = (9 * 1024**3 + 9) // 10  # At least 0.9 GiB for compressed archives.
WITNESS_NAME = "ignored/witness.raw"
WITNESS = b"An unselected memory archive member.\n"


def make_archive(destination, format_name, capture, member_name):
    with capture.open("rb") as source:
        if format_name == "zip":
            with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                witness = zipfile.ZipInfo(WITNESS_NAME)
                witness.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(witness, WITNESS)
                member = zipfile.ZipInfo(member_name)
                member.compress_type = zipfile.ZIP_DEFLATED
                member.file_size = capture.stat().st_size
                with archive.open(member, "w") as output:
                    shutil.copyfileobj(source, output, 1024**2)
        else:
            with destination.open("wb") as output:
                stream = (
                    gzip.GzipFile(filename="", mode="wb", fileobj=output, mtime=0, compresslevel=6)
                    if format_name == "tar.gz"
                    else nullcontext(output)
                )
                with (
                    stream as tar_output,
                    tarfile.open(
                        fileobj=tar_output, mode="w|", format=tarfile.USTAR_FORMAT
                    ) as archive,
                ):
                    for name, size, contents in (
                        (WITNESS_NAME, len(WITNESS), BytesIO(WITNESS)),
                        (member_name, capture.stat().st_size, source),
                    ):
                        member = tarfile.TarInfo(name)
                        member.size = size
                        archive.addfile(member, contents)


def require_space(path, minimum):
    available = shutil.disk_usage(path).free
    if available < minimum:
        raise ValueError(f"Scratch has {available:,} bytes free. This step requires {minimum:,}.")


def qualify_archive(capture, capture_sha, format_name, scratch):
    capture_size = capture.stat().st_size
    # Attach makes a verified copy before the generated input can be removed.
    minimum = 2 * capture_size + 1024**2 if format_name == "tar" else MIN_FREE_BYTES
    require_space(scratch, max(minimum, MIN_FREE_BYTES))
    member_name = f"acquisition/nested/{capture.name}"
    with TemporaryDirectory(prefix=f"memory-{format_name}-", dir=scratch) as temporary:
        root = Path(temporary)
        app = create_app(root / "cases", memory_worker=[str(root / "no-worker")])
        with TestClient(app) as client:
            case_id = (
                client.post("/api/cases", json={"name": f"Public Linux {format_name}"})
                .raise_for_status()
                .json()["id"]
            )
            memory = f"/api/cases/{case_id}/memory"
            case = app.state.library.library.folder(case_id)
            original = case / "evidence" / f"linux-capture.{format_name}"
            original.parent.mkdir(exist_ok=True)
            make_archive(original, format_name, capture, member_name)
            size = original.stat().st_size
            original_sha = sha256(original)

            require_space(root, size)
            container = (
                client.post(
                    f"{memory}/sources/attach", json={"source": str(original), "os": "linux"}
                )
                .raise_for_status()
                .json()
            )
            storage = MemorySources(case)
            container_sha = sha256(storage.source_path(container["id"], verify=False))
            if (
                container_sha != original_sha
                or container["sha256"] != original_sha
                or container["size"] != size
            ):
                raise ValueError("The acquired archive differs from the generated container.")
            original.unlink()  # Only the generated input. Host keeps the verified copy.
            require_space(root, capture_size)

            url = f"{memory}/sources/{container['id']}/members"
            listing = client.get(url).raise_for_status().json()
            candidates = {item["name"]: item for item in listing["members"]}
            if (
                listing["format"] != format_name
                or set(candidates) != {WITNESS_NAME, member_name}
                or candidates[WITNESS_NAME]["size"] != len(WITNESS)
            ):
                raise ValueError("Host did not list the expected nested capture and witness.")
            chosen = candidates[member_name]
            result = (
                client.post(url, json={"member_id": chosen["id"], "os": "linux"})
                .raise_for_status()
                .json()
            )
            actual_sha = sha256(storage.source_path(result["id"], verify=False))
            provenance = {
                "id": container["id"],
                "sha256": original_sha,
                "member": member_name,
                "index": chosen["index"],
                "format": format_name,
            }
            if (
                chosen["size"] != capture_size
                or result["size"] != capture_size
                or result["sha256"] != capture_sha
                or actual_sha != capture_sha
                or result["archive"] != provenance
            ):
                raise ValueError(
                    "The selected member differs from the public capture or its receipt."
                )
            inventory = client.get(memory).raise_for_status().json()
            if {item["id"] for item in inventory["sources"]} != {
                container["id"],
                result["id"],
            } or inventory["runs"]:
                raise ValueError(
                    "The case should contain only the archive and the selected member."
                )
            return {
                "format": format_name,
                "container_bytes": size,
                "container_sha256": container_sha,
                "listed_members": list(candidates),
                "member_bytes": result["size"],
                "member_sha256": actual_sha,
                "archive_receipt": provenance,
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, required=True)
    parser.add_argument(
        "--scratch",
        type=Path,
        required=True,
        help="Existing directory for temporary archives and cases",
    )
    parser.add_argument("--format", action="append", choices=FORMATS)
    args = parser.parse_args()
    os.environ["FIREBLADE_OFFLINE"] = "1"
    name, expected_sha, _, _ = FIXTURES["linux"]
    try:
        scratch = args.scratch.resolve(strict=True)
        require_space(scratch, MIN_FREE_BYTES)
        capture = (args.fixtures / name).resolve(strict=True)
        if sha256(capture) != expected_sha:
            raise ValueError(f"Unexpected capture SHA-256: {capture}")
        for format_name in dict.fromkeys(args.format or FORMATS):
            print(
                json.dumps(qualify_archive(capture, expected_sha, format_name, scratch)), flush=True
            )
    except (HTTPStatusError, OSError, ValueError, KeyError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
