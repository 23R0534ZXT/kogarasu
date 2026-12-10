"""Generate a deterministic, explicitly synthetic multi-family folder for stress tests.

The generated files occupy real disk space; they are not sparse stand-ins for an
acquired corpus. Repeated blocks keep generation memory bounded and intentionally
make the data compressible. Do not use this workload as a reader qualification.
"""

import argparse
import csv
import hashlib
import io
import json
import shutil
from pathlib import Path

FAMILIES = ("evtx", "amcache", "prefetch", "mftecmd", "srum", "exports")


def block(family, partition, rows):
    """One deterministic block, unique per file, with two schemas per family."""
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    first = 8 * (partition % 2)
    writer.writerow(
        ["Timestamp", "RecordID", "Host", "User", "Path", "Description", "Partition"]
        + [f"{family}_Field{i}" for i in range(first, first + 12)]
    )
    for index in range(rows):
        writer.writerow(
            [
                f"2026-11-{partition % 28 + 1:02}T{index % 24:02}:{index % 60:02}:{index // 60 % 60:02}Z",
                f"{index:012d}",
                f"workstation-{index % 80:03}",
                f"user{index % 150:03}",
                rf"C:\Windows\Lab\{family}\file-{index:08}.dat",
                f"Benign synthetic lab record {index:012d}; " + "Forensic artifact detail " * 9,
                f"{partition:06d}",
                *[
                    f"v{index:08}-{field:02}-{(index * 17 + field) % 10000:04}"
                    for field in range(12)
                ],
            ]
        )
    header, *records = stream.getvalue().encode("utf-8").splitlines(keepends=True)
    return header, records


def estimated_bytes(files_per_family, rows_per_file, block_rows):
    # Partition/index values have fixed-width encodings, and both schema shapes
    # have nearly identical header widths. Calculate each exact header length.
    full, tail = divmod(rows_per_file, block_rows)
    total = 0
    for family in FAMILIES:
        for shape in range(min(files_per_family, 2)):
            header, records = block(family, shape, block_rows)
            size = len(header) + full * sum(map(len, records)) + sum(map(len, records[:tail]))
            count = (files_per_family + 1 - shape) // 2
            total += count * size
    return total


def generate(directory, *, files_per_family, rows_per_file, block_rows, reserve_bytes=0):
    directory = Path(directory).resolve()
    if directory.exists():
        raise FileExistsError(directory)
    if not 1 <= files_per_family <= 10000:
        raise ValueError("Use between 1 and 10,000 files per family")
    if rows_per_file < 1 or not 1 <= block_rows <= min(rows_per_file, 100000):
        raise ValueError("Use positive rows and a block of at most 100,000 rows")
    if reserve_bytes < 0:
        raise ValueError("The reserved storage must be nonnegative")
    parent = directory.parent
    if not parent.is_dir():
        raise ValueError("The destination parent must already exist")
    expected = estimated_bytes(files_per_family, rows_per_file, block_rows)
    if shutil.disk_usage(parent).free < expected + reserve_bytes:
        raise ValueError(f"The generated folder needs {expected:,} bytes, plus the chosen reserve")
    directory.mkdir()
    files = []
    full, tail = divmod(rows_per_file, block_rows)
    for family in FAMILIES:
        folder = directory / family
        folder.mkdir()
        for partition in range(files_per_family):
            header, records = block(family, partition, block_rows)
            data = b"".join(records)
            extra = b"".join(records[:tail])
            path = folder / f"{family}-{partition:06d}.csv"
            digest = hashlib.sha256()
            with path.open("xb") as output:
                output.write(header)
                digest.update(header)
                for _ in range(full):
                    output.write(data)
                    digest.update(data)
                if extra:
                    output.write(extra)
                    digest.update(extra)
            files.append(
                dict(
                    path=path.relative_to(directory).as_posix(),
                    rows=rows_per_file,
                    bytes=path.stat().st_size,
                    sha256=digest.hexdigest(),
                )
            )
    total = sum(item["bytes"] for item in files)
    if total != expected:
        raise AssertionError(f"Generated {total:,} bytes, expected {expected:,}")
    corpus = hashlib.sha256()
    for item in sorted(files, key=lambda item: item["path"]):
        corpus.update(json.dumps([item["path"], item["sha256"]], separators=(",", ":")).encode())
        corpus.update(b"\n")
    return dict(
        source_kind="synthetic",
        files=len(files),
        rows=len(files) * rows_per_file,
        source_bytes=total,
        families=list(FAMILIES),
        files_per_family=files_per_family,
        rows_per_file=rows_per_file,
        block_rows=block_rows,
        corpus_sha256=corpus.hexdigest(),
        file_manifest=files,
        caveat="Actual physical CSV bytes, deliberately repetitive and compressible; not acquired evidence.",
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument(
        "--manifest", required=True, type=Path, help="New JSON path outside the source"
    )
    parser.add_argument("--files-per-family", type=int, default=4)
    parser.add_argument("--rows-per-file", type=int, default=10000)
    parser.add_argument("--block-rows", type=int, default=10000)
    parser.add_argument("--reserve-bytes", type=int, default=0)
    args = parser.parse_args(argv)
    if (
        args.manifest.exists()
        or not args.manifest.resolve().parent.is_dir()
        or args.manifest.resolve().is_relative_to(args.directory.resolve())
    ):
        parser.error("The manifest must be a new path outside the generated source")
    result = generate(
        args.directory,
        files_per_family=args.files_per_family,
        rows_per_file=args.rows_per_file,
        block_rows=args.block_rows,
        reserve_bytes=args.reserve_bytes,
    )
    with args.manifest.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    print(
        json.dumps(
            {key: value for key, value in result.items() if key != "file_manifest"}, indent=2
        )
    )
    return result


if __name__ == "__main__":
    main()
