"""A 70 GiB logical lastlog costs stored extents, including whole collection routing."""

import errno
import gzip
import hashlib
import io
import os
import shutil
import sqlite3
import stat
import struct
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

from fireblade.core import archives, catscale, external_archives
from fireblade.core.collection import Collection, ToolPack
from fireblade.core.engine import Case
from fireblade.core.models import View

WIDTH = 292
LOGICAL_SIZE = 75_044_000_292
MEMBER = "catscale_out/Logs/lastlog"
ARCHIVE_MEMBER = "exports/catscale_scale-20261102-1000.tar.gz"
RECORDS = (
    (
        100_000_001,
        29_200_000_292,
        1707297011,
        "2024-02-07T09:10:11+00:00",
        "tty-scale-a",
        "recorded-host-a",
    ),
    (
        257_000_000,
        75_044_000_000,
        1707297012,
        "2024-02-07T09:10:12+00:00",
        "tty-scale-b",
        "recorded-host-b",
    ),
)
ROOT_CONTEXT = "Logs/scale-20261102-1000/"
TOPOLOGIES = [
    pytest.param(ARCHIVE_MEMBER, None, 0, "collect.zip", id="named-catscale"),
    pytest.param(
        "catscale_out/" + ROOT_CONTEXT + "temp.zip",
        "deep.tar.gz",
        0,
        "collect.zip",
        id="default-root",
    ),
    pytest.param(
        "CatScale_Output/" + ROOT_CONTEXT + "temp.zip",
        "deep.tar.gz",
        0,
        "collect.zip",
        id="underscore-root",
    ),
    pytest.param(
        "CatScale Output/" + ROOT_CONTEXT + "temp.zip",
        "deep.tar.gz",
        0,
        "collect.zip",
        id="spaced-root",
    ),
    pytest.param(
        "catscale_out/" + ROOT_CONTEXT + "temp.blob",
        "deep.tar.gz",
        0,
        "collect.zip",
        id="opaque-owner-zip",
    ),
    pytest.param(
        "catscale_out/" + ROOT_CONTEXT + "temp.zip",
        "deep.blob",
        0,
        "collect.zip",
        id="opaque-sparse-targz",
    ),
    pytest.param(
        "catscale_out/" + ROOT_CONTEXT + "temp.zip",
        "deep.tar.gz",
        10,
        "collect.zip",
        id="ten-blob-targz",
    ),
    pytest.param(
        "CatScale Output/" + ROOT_CONTEXT + "temp.zip",
        "deep.tar.gz",
        10,
        "collect.zip",
        id="spaced-root-ten-blob-targz",
    ),
    pytest.param(
        "catscale_out/" + ROOT_CONTEXT + "temp.zip",
        "deep.tar.gz",
        0,
        "opaque.payload",
        id="opaque-outer-zip",
    ),
    pytest.param(
        "CatScale Output/" + ROOT_CONTEXT + "temp.blob",
        "deep.tar.gz",
        10,
        "collect.zip",
        id="opaque-owner-ten-blob-targz",
    ),
]


def marker_name(level):
    return f"catscale_out/System_Info/branch-{level}.txt"


def container_bytes(kind, entries):
    buffer = io.BytesIO()
    if kind == "zip":
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, content in entries:
                archive.writestr(name, content)
    else:
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            for name, content in entries:
                item = tarfile.TarInfo(name)
                item.size = len(content)
                archive.addfile(item, io.BytesIO(content))
    return buffer.getvalue()


def routed_payload(sparse_bytes, leaf_name, wrapper_count):
    if leaf_name is None:
        return sparse_bytes
    content = sparse_bytes
    for level in reversed(range(1, wrapper_count + 1)):
        child = leaf_name if level == wrapper_count else f"level-{level + 1:02d}.blob"
        content = container_bytes(
            "tar.gz",
            [
                (marker_name(f"{level:02d}"), f"Depth: level-{level:02d}\n".encode()),
                (child, content),
            ],
        )
    child = "level-01.blob" if wrapper_count else leaf_name
    return container_bytes("zip", [(marker_name("temp"), b"Depth: temp\n"), (child, content)])


def expected_route(label, leaf_name, wrapper_count, sparse_member=MEMBER):
    """Fixed member order and explicit gzip/TAR hops form the fixture oracle."""
    members, markers = [(label, "archive")], []
    path = label
    if leaf_name is not None:
        marker = path + "[entry 1]!/" + marker_name("temp")
        members.append((marker, "complete"))
        markers.append(("temp", marker))
        path += "[entry 2]!/" + ("level-01.blob" if wrapper_count else leaf_name)
        for level in range(1, wrapper_count + 1):
            members.append((path, "archive"))
            path += f"!/level-{level:02d}.blob.decompressed"
            members.append((path, "archive"))
            marker = path + "[entry 1]!/" + marker_name(f"{level:02d}")
            members.append((marker, "complete"))
            markers.append((f"level-{level:02d}", marker))
            child = leaf_name if level == wrapper_count else f"level-{level + 1:02d}.blob"
            path += "[entry 2]!/" + child
        members.append((path, "archive"))
        if leaf_name.endswith(".blob"):
            path += "!/" + leaf_name + ".decompressed"
            members.append((path, "archive"))
    sparse_path = path + "[entry 1]!/" + sparse_member
    members.append((sparse_path, "complete"))
    return members, markers, sparse_path


def generic_transport_route(label, leaf_name, wrapper_count):
    markers = [("temp", label + "!/" + marker_name("temp"))]
    path = label + "!/" + ("level-01.blob" if wrapper_count else leaf_name)
    for level in range(1, wrapper_count + 1):
        markers.append((f"level-{level:02d}", path + "!/" + marker_name(f"{level:02d}")))
        path += "!/" + (leaf_name if level == wrapper_count else f"level-{level + 1:02d}.blob")
    return path, markers


def case_rows(report):
    rows = []
    for document in report["documents"]:
        case = Case(document["path"])
        try:
            for offset in range(0, case.count(View()), case.PAGE_SIZE):
                rows.extend(
                    dict(zip(case.headers, row[1:])) for row in case.page(View(), offset=offset)
                )
        finally:
            case.close()
    return rows


def sparse_identity(path):
    info = path.stat()
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_blocks,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


@pytest.fixture(scope="module")
def native_sparse_archive(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("native-sparse-lastlog")
    tar = shutil.which("tar")
    if tar is None or "GNU tar" not in subprocess.check_output([tar, "--version"], text=True):
        pytest.skip("GNU tar is required for a native sparse archive fixture")
    if "--hole-detection" not in subprocess.check_output([tar, "--help"], text=True) or not all(
        hasattr(os, flag) for flag in ("SEEK_DATA", "SEEK_HOLE", "pread")
    ):
        pytest.skip("GNU sparse seek support is unavailable")

    # Confirm allocation and both seek APIs using at most 1 MiB before asking
    # this filesystem to represent the much larger sparse address space.
    probe = tmp_path / "sparse-capability-probe"
    probe_size = 1024 * 1024
    try:
        with probe.open("wb", buffering=0) as stream:
            stream.seek(4096)
            stream.write(b"A" * WIDTH)
            stream.seek(probe_size - WIDTH)
            stream.write(b"B" * WIDTH)
        probe_info = probe.stat()
        if not hasattr(probe_info, "st_blocks") or probe_info.st_blocks * 512 >= 64 * 1024:
            pytest.skip("Filesystem does not preserve the bounded sparse capability probe")
        with probe.open("rb", buffering=0) as stream:
            first_data = os.lseek(stream.fileno(), 0, os.SEEK_DATA)
            first_hole = os.lseek(stream.fileno(), first_data, os.SEEK_HOLE)
            second_data = os.lseek(stream.fileno(), first_hole, os.SEEK_DATA)
            final_hole = os.lseek(stream.fileno(), second_data, os.SEEK_HOLE)
        if not (
            0 < first_data <= 4096
            and 4096 + WIDTH <= first_hole < second_data <= probe_size - WIDTH
            and final_hole == probe_size
        ):
            pytest.skip("Filesystem does not expose the probe's leading and internal holes")
    except OSError as exc:
        if exc.errno in {
            errno.EINVAL,
            errno.ENXIO,
            errno.ENOSYS,
            errno.ENOTSUP,
            errno.EOPNOTSUPP,
            errno.EFBIG,
            errno.EOVERFLOW,
        }:
            pytest.skip(f"Sparse fixture capability probe is unsupported: {exc}")
        raise
    finally:
        probe.unlink(missing_ok=True)

    # This loose file is outside the selected collection. Never hash it or read
    # its zero holes: only stat it and pread the two known 292-byte records.
    fixture_root = tmp_path / "fixture"
    lastlog = fixture_root / MEMBER
    lastlog.parent.mkdir(parents=True)
    payloads = [
        struct.pack("<i32s256s", seconds, terminal.encode(), host.encode())
        for _uid, _offset, seconds, _date, terminal, host in RECORDS
    ]
    try:
        with lastlog.open("wb", buffering=0) as stream:
            for record, (uid, offset, *_rest) in zip(payloads, RECORDS):
                assert uid * WIDTH == offset and len(record) == WIDTH
                stream.seek(offset)
                stream.write(record)
    except OverflowError:
        lastlog.unlink(missing_ok=True)
        pytest.skip("Platform cannot represent the 70 GiB sparse fixture offsets")
    except OSError as exc:
        if exc.errno in {errno.EFBIG, errno.EOVERFLOW}:
            lastlog.unlink(missing_ok=True)
            pytest.skip(f"Filesystem cannot represent the 70 GiB sparse fixture: {exc}")
        raise
    info = lastlog.stat()
    if not hasattr(info, "st_blocks") or info.st_blocks * 512 >= 64 * 1024:
        pytest.skip("Filesystem does not preserve the sparse fixture's tiny data extents")
    assert info.st_size == LOGICAL_SIZE and 69 * 1024**3 < LOGICAL_SIZE < 71 * 1024**3
    with lastlog.open("rb", buffering=0) as stream:
        try:
            first_data = os.lseek(stream.fileno(), 0, os.SEEK_DATA)
            first_hole = os.lseek(stream.fileno(), first_data, os.SEEK_HOLE)
        except OSError:
            pytest.skip("Filesystem does not expose sparse extent queries")
        if not 0 < first_data < first_hole < LOGICAL_SIZE:
            pytest.skip("Filesystem does not expose the fixture's leading and internal holes")
        assert [os.pread(stream.fileno(), WIDTH, row[1]) for row in RECORDS] == payloads
    original_identity = sparse_identity(lastlog)

    archive = tmp_path / "catscale_scale-20261102-1000.tar.gz"
    subprocess.run(
        [
            tar,
            "--format=gnu",
            "--sparse",
            "--hole-detection=seek",
            "-czf",
            str(archive),
            "-C",
            str(fixture_root),
            MEMBER,
        ],
        check=True,
        capture_output=True,
    )
    assert archive.stat().st_size < 64 * 1024
    archive_digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    with tarfile.open(archive, "r:gz") as native:
        item = next(iter(native))
        assert item.name == MEMBER and item.issparse() and item.size == LOGICAL_SIZE
        stored = sum(length for _offset, length in item.sparse)
        assert 2 * WIDTH <= stored < 64 * 1024
        windows = [
            (offset // WIDTH * WIDTH, (offset + length + WIDTH - 1) // WIDTH * WIDTH)
            for offset, length in item.sparse
            if length
        ]
    yield archive, archive_digest, lastlog, payloads, original_identity, info, stored, windows
    assert sparse_identity(lastlog) == original_identity
    with lastlog.open("rb", buffering=0) as stream:
        assert [os.pread(stream.fileno(), WIDTH, row[1]) for row in RECORDS] == payloads
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == archive_digest


@pytest.mark.parametrize(("archive_member", "leaf_name", "wrapper_count", "outer_name"), TOPOLOGIES)
def test_collection_reads_seventy_gib_sparse_lastlog_from_gnu_targz_inside_zip(
    tmp_path,
    monkeypatch,
    record_testsuite_property,
    request,
    native_sparse_archive,
    archive_member,
    leaf_name,
    wrapper_count,
    outer_name,
):
    assert_sparse_collection(
        tmp_path,
        monkeypatch,
        record_testsuite_property,
        request,
        native_sparse_archive,
        archive_member,
        leaf_name,
        wrapper_count,
        outer_name,
    )


def assert_sparse_collection(
    tmp_path,
    monkeypatch,
    record_testsuite_property,
    request,
    native_sparse_archive,
    archive_member,
    leaf_name,
    wrapper_count,
    outer_name,
    sparse_member=MEMBER,
):
    archive, archive_digest, lastlog, payloads, original_identity, info, stored, windows = (
        native_sparse_archive
    )
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == archive_digest
    content = routed_payload(archive.read_bytes(), leaf_name, wrapper_count)
    content_digest = hashlib.sha256(content).hexdigest()

    root = tmp_path / "collect"
    root.mkdir()
    source = root / outer_name
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as outer:
        outer.writestr(archive_member, content)
    native_csv = root / "independent.csv"
    native_csv.write_bytes(b"Asset,Count\nIndependent,17\n")
    digests = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (source, native_csv)}

    # Observe the real sparse TAR reader and decompressor. The read guard fails
    # before an accidental full-member read can allocate or walk 70 GiB of zeros.
    original_member_read = tarfile._FileInFile.read
    reads = {"gzip_bytes": 0, "member_bytes": 0, "member_calls": 0, "spans": []}

    def bounded_member_read(raw, size=None):
        if raw.size != LOGICAL_SIZE:
            return original_member_read(raw, size)
        remaining = raw.size - raw.position
        requested = min(remaining, remaining if size is None or size < 0 else size)
        assert 0 <= requested <= 64 * 1024, "Sparse member requested a logical-hole-sized read"
        start = raw.position
        if requested:
            assert any(left <= start and start + requested <= right for left, right in windows)
        data = original_member_read(raw, size)
        reads["member_calls"] += 1
        reads["member_bytes"] += len(data)
        assert reads["member_calls"] <= 128 and reads["member_bytes"] <= 256 * 1024
        if data:
            reads["spans"].append((start, len(data)))
        return data

    def measure_gzip_read(read):
        def measured(stream, size=-1):
            data = read(stream, size)
            reads["gzip_bytes"] += len(data)
            assert reads["gzip_bytes"] <= 1024 * 1024
            return data

        return measured

    output = tmp_path / "results"
    with monkeypatch.context() as observe:
        observe.setattr(tarfile._FileInFile, "read", bounded_member_read)
        observe.setattr(gzip.GzipFile, "read", measure_gzip_read(gzip.GzipFile.read))
        observe.setattr(gzip.GzipFile, "read1", measure_gzip_read(gzip.GzipFile.read1))
        report = Collection(root, output, ToolPack(tmp_path / "no-engines")).parse()

    dispositions = [
        (entry.get("label", entry["path"]), entry["status"], entry.get("reason", ""))
        for entry in report["files"]
    ]
    assert report["status"] == "complete", dispositions
    assert all(entry["status"] == "complete" for entry in report["files"]), dispositions
    generic_owner = archive_member.endswith(".blob")
    assert len(report["files"]) == (5 + 2 * wrapper_count if generic_owner else 3), dispositions
    files = {entry["path"]: entry for entry in report["files"]}
    assert files[str(native_csv)]["tools"] == ["native"]
    inner = next(
        entry for entry in report["files"] if entry.get("archive_member") == archive_member
    )
    label = outer_name + "!/" + archive_member
    assert (inner["label"], inner["container"], inner["archive_depth"], inner["sha256"]) == (
        label,
        str(source),
        1,
        content_digest,
    )
    if generic_owner:
        reader_label, markers = generic_transport_route(label, leaf_name, wrapper_count)
        inner = next(entry for entry in report["files"] if entry.get("label") == reader_label)
        expected_members, reader_markers, member_path = expected_route(
            reader_label, None, 0, sparse_member
        )
    else:
        expected_members, markers, member_path = expected_route(
            label, leaf_name, wrapper_count, sparse_member
        )
        reader_markers = markers
    run = next(run for run in inner["runs"] if run.get("catscale"))
    parsed = run["catscale"]
    assert (parsed["structured"], parsed["raw"], parsed["inventoried"], parsed["warnings"]) == (
        2 + len(reader_markers),
        0,
        0,
        [],
    )
    assert [(member["path"], member["status"]) for member in parsed["members"]] == expected_members
    member = next(member for member in parsed["members"] if member["path"] == member_path)
    assert (member["kind"], member["size"], member["stored_size"], member["rows"]) == (
        "sparse lastlog",
        LOGICAL_SIZE,
        stored,
        2,
    )

    assert len(report["documents"]) == (wrapper_count + 3 if generic_owner else 3 if markers else 2)
    rows = case_rows(report)
    assert [(row["Asset"], row["Count"]) for row in rows if "Asset" in row] == [
        ("Independent", "17")
    ]
    assert sorted(
        (row["Clé"], row["Valeur"], row["Texte brut"], row["Source"])
        for row in rows
        if row.get("Clé") == "Depth"
    ) == sorted(("Depth", value, "Depth: " + value, path) for value, path in markers)
    assert len(rows) == 3 + len(markers)
    logs = [row for row in rows if "UID" in row]
    fields = (
        "UID",
        "Offset",
        "Horodatage",
        "Chemin",
        "Hôte déclaré",
        "Hôte",
        "Collecte",
        "Type",
        "Lecture",
        "Texte brut",
        "Source",
    )
    assert [tuple(row[field] for field in fields) for row in logs] == [
        (
            str(uid),
            str(offset),
            date,
            terminal,
            host,
            "scale",
            "20261102-1000",
            "lastlog glibc LE",
            "Structured",
            payload.hex(),
            member_path,
        )
        for payload, (uid, offset, _seconds, date, terminal, host) in zip(payloads, RECORDS)
    ]
    assert 0 < reads["gzip_bytes"] <= 1024 * 1024 and 0 < reads["member_bytes"] <= 256 * 1024
    assert all(
        any(
            start <= offset and offset + WIDTH <= start + length for start, length in reads["spans"]
        )
        for _uid, offset, *_rest in RECORDS
    )
    output_files = [path for path in output.rglob("*") if stat.S_ISREG(path.lstat().st_mode)]
    assert output_files and all(path.stat().st_size < 16 * 1024**2 for path in output_files)
    output_allocated = sum(path.stat().st_blocks * 512 for path in output_files)
    assert output_allocated < 32 * 1024**2
    assert sparse_identity(lastlog) == original_identity
    with lastlog.open("rb", buffering=0) as stream:
        assert [os.pread(stream.fileno(), WIDTH, row[1]) for row in RECORDS] == payloads
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == archive_digest
    assert all(files[str(path)]["sha256"] == digest for path, digest in digests.items())
    assert all(
        hashlib.sha256(path.read_bytes()).hexdigest() == digest for path, digest in digests.items()
    )
    for metric, value in {
        "logical_bytes": LOGICAL_SIZE,
        "original_allocated_bytes": info.st_blocks * 512,
        "tar_stored_bytes": stored,
        "tar_gzip_bytes": archive.stat().st_size,
        "zip_bytes": source.stat().st_size,
        "gzip_read_bytes": reads["gzip_bytes"],
        "member_read_bytes": reads["member_bytes"],
        "member_read_calls": reads["member_calls"],
        "output_allocated_bytes": output_allocated,
    }.items():
        record_testsuite_property(
            "catscale_sparse_" + request.node.callspec.id + "_" + metric, value
        )


@pytest.mark.parametrize(
    ("folder", "basename", "collector_context"),
    [
        ("ordinary", "capture.zip", False),
        ("ordinary", "capture.blob", False),
        ("catscale_out", "capture.blob", True),
        ("CatScale Output", "capture.blob", True),
        ("CatScale Output backup", "capture.blob", False),
        ("host-catscale_out", "capture.blob", False),
        ("CatScale_Output_old", "capture.blob", False),
        ("ordinary", "Security.evtx", False),
        ("catscale_out", "capture.xlsx", True),
        ("CatScale Output", "capture.docx", True),
    ],
)
def test_generic_archives_and_misleading_document_names_keep_native_csv_routing(
    tmp_path, folder, basename, collector_context
):
    root = tmp_path / folder
    source = root / "Logs" / basename
    source.parent.mkdir(parents=True)
    source.write_bytes(container_bytes("zip", [("independent.csv", b"Asset,Count\nOutside,23\n")]))
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    assert catscale.recognized(source) is collector_context
    assert archives.archive_kind(source) == "zip"

    report = Collection(root, tmp_path / "results", ToolPack(tmp_path / "no-engines")).parse()

    assert report["status"] == "complete" and len(report["files"]) == 2
    assert all(entry["status"] == "complete" for entry in report["files"])
    owner, child = report["files"]
    assert owner["kind"] == "archive" and owner["tools"] == []
    assert child["archive_member"] == "independent.csv" and child["tools"] == ["native"]
    assert [(row["Asset"], row["Count"]) for row in case_rows(report)] == [("Outside", "23")]
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("folder", ["catscale_out", "CatScale_Output", "CatScale Output"])
def test_opaque_plaintext_in_collection_context_is_not_forced_into_zip_reader(tmp_path, folder):
    source = tmp_path / folder / "Logs" / "opaque.blob"
    source.parent.mkdir(parents=True)
    text = "Nov  2 10:00:00 node sshd[777]: Opaque plaintext stays visible"
    source.write_text(text + "\n", encoding="utf-8")
    assert archives.archive_kind(source) is None

    report = Collection(source, tmp_path / "results", ToolPack(tmp_path / "no-engines")).parse()

    assert report["status"] == "complete" and len(report["files"]) == 1
    entry = report["files"][0]
    assert entry["status"] == "complete" and entry["tools"] == ["CatScale"]
    assert [
        (member["path"], member["status"]) for member in entry["runs"][0]["catscale"]["members"]
    ] == [(str(source), "complete")]
    assert [(row["PID"], row["Texte brut"], row["Source"]) for row in case_rows(report)] == [
        ("777", text, str(source))
    ]


@pytest.mark.parametrize("folder", ["ordinary", "CatScale Output"])
def test_opaque_zip_keeps_native_readers_for_csv_sqlite_and_real_workbook(tmp_path, folder):
    import openpyxl

    workbook = openpyxl.Workbook()
    workbook.active.append(["Asset", "Count"])
    workbook.active.append(["Workbook", 31])
    document = io.BytesIO()
    workbook.save(document)
    workbook.close()
    database = tmp_path / "database.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE observations (Asset TEXT, Count INTEGER)")
        connection.execute("INSERT INTO observations VALUES ('Database', 42)")
    source = tmp_path / folder / "Logs" / "capture.blob"
    source.parent.mkdir(parents=True)
    source.write_bytes(
        container_bytes(
            "zip",
            [
                ("independent.csv", b"Asset,Count\nOutside,23\n"),
                ("data.db", database.read_bytes()),
                ("book.xlsx", document.getvalue()),
            ],
        )
    )
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    collection = Collection(source, tmp_path / "results", ToolPack(tmp_path / "no-engines"))
    collection.read_everything = True

    report = collection.parse()

    assert report["status"] == "complete"
    assert all(entry["status"] == "complete" for entry in report["files"])
    members = {entry.get("archive_member"): entry for entry in report["files"]}
    assert {
        name: members[name]["tools"] for name in ("independent.csv", "data.db", "book.xlsx")
    } == {
        "independent.csv": ["native"],
        "data.db": ["SQLECmd"],
        "book.xlsx": ["Inventory"],
    }
    assert archives.archive_kind(members["book.xlsx"]["path"]) is None
    rows = case_rows(report)
    assert sorted((row["Asset"], row["Count"]) for row in rows if "Asset" in row) == [
        ("Database", "42"),
        ("Outside", "23"),
    ]
    assert any(row.get("Name") == "book.xlsx" for row in rows)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_encrypted_opaque_zip_keeps_catscale_password_and_integrity_checks(tmp_path):
    pyzipper = pytest.importorskip("pyzipper")
    source = tmp_path / "CatScale Output" / "Logs" / "capture.blob"
    source.parent.mkdir(parents=True)
    password = b"public-catscale-routing-fixture"
    text = "Nov  2 10:00:00 node sshd[778]: Encrypted fixture stays visible"
    with pyzipper.AESZipFile(source, "w", encryption=pyzipper.WZ_AES) as archive:
        archive.setpassword(password)
        archive.writestr("auth.log", (text + "\n").encode())
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    requests = []

    def answer(label, retry, *options):
        assert not retry, f"Synthetic fixture credential was rejected: {label}"
        requests.append(label)
        return password

    collection = Collection(source, tmp_path / "results", ToolPack(tmp_path / "no-engines"))
    collection.request_archive_password = answer
    report = collection.parse()

    assert report["status"] == "complete" and len(report["files"]) == 2 and len(requests) == 1
    assert report["files"][0]["status"] == "complete"
    assert report["files"][0]["tools"] == []
    assert report["files"][1]["tools"] == ["CatScale"]
    assert [(row["PID"], row["Texte brut"], row["Source"]) for row in case_rows(report)] == [
        ("778", text, "capture.blob!/auth.log")
    ]
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("basename", ["lastlog.1", "lastlogger.1"])
def test_rotated_sparse_lastlog_reuses_the_declared_binary_filename_contract(
    tmp_path, monkeypatch, record_testsuite_property, request, native_sparse_archive, basename
):
    _archive, _digest, lastlog, payloads, identity, info, stored, windows = native_sparse_archive
    archive = tmp_path / "catscale_scale-20261102-1000.tar.gz"
    subprocess.run(
        [
            shutil.which("tar"),
            "--format=gnu",
            "--sparse",
            "--hole-detection=seek",
            f"--transform=s,lastlog$,{basename},",
            "-czf",
            str(archive),
            "-C",
            str(lastlog.parents[2]),
            MEMBER,
        ],
        check=True,
        capture_output=True,
    )
    assert archive.stat().st_size < 64 * 1024
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    member = "catscale_out/Logs/" + basename
    with tarfile.open(archive, "r:gz") as incoming:
        item = next(iter(incoming))
        assert item.name == member and item.issparse() and item.size == LOGICAL_SIZE
    if basename == "lastlog.1":
        assert_sparse_collection(
            tmp_path,
            monkeypatch,
            record_testsuite_property,
            request,
            (archive, digest, lastlog, payloads, identity, info, stored, windows),
            ARCHIVE_MEMBER,
            None,
            0,
            "collect.zip",
            sparse_member=member,
        )
    else:
        original_read = tarfile._FileInFile.read

        def refuse_unknown_sparse_reads(raw, size=None):
            assert raw.size != LOGICAL_SIZE, "Unrecognized sparse filename was read as lastlog"
            return original_read(raw, size)

        with monkeypatch.context() as observe:
            observe.setattr(tarfile._FileInFile, "read", refuse_unknown_sparse_reads)
            report = Collection(
                archive, tmp_path / "results", ToolPack(tmp_path / "no-engines")
            ).parse()
        parsed = report["files"][0]["runs"][0]["catscale"]
        assert parsed["structured"] == 0 and parsed["inventoried"] == 1
        assert (parsed["members"][-1]["status"], parsed["members"][-1]["kind"]) == (
            "skipped",
            "sparse",
        )
        assert parsed["members"][-1]["path"] == str(archive) + "[entry 1]!/" + member
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest


def test_public_rar_keeps_collector_context_and_native_csv_sibling(tmp_path):
    if not external_archives.available("rar"):
        pytest.skip("RAR Host decoder is unavailable")
    fixture = Path(__file__).parents[1] / "fixtures" / "rar" / "rar5-psw.rar"
    fixture_digest = hashlib.sha256(fixture.read_bytes()).hexdigest()
    source = tmp_path / "CatScale Output" / "Logs" / "capture.blob"
    source.parent.mkdir(parents=True)
    source.write_bytes(
        container_bytes(
            "zip",
            [
                ("independent.csv", b"Asset,Count\nOutside,23\n"),
                ("encrypted.rar", fixture.read_bytes()),
            ],
        )
    )
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    collection = Collection(source, tmp_path / "results", ToolPack(tmp_path / "no-engines"))
    requests = []

    def answer(label, retry, *options):
        assert not retry, f"Public fixture credential was rejected: {label}"
        requests.append(label)
        return b"password"

    collection.request_archive_password = answer
    report = collection.parse()

    assert report["status"] == "complete" and len(requests) == 1
    assert all(entry["status"] == "complete" for entry in report["files"])
    members = {entry.get("archive_member"): entry for entry in report["files"]}
    assert members["independent.csv"]["tools"] == ["native"]
    assert members["encrypted.rar"]["tools"] == []
    assert all(members[name]["tools"] == ["CatScale"] for name in ("stest1.txt", "stest2.txt"))
    rows = case_rows(report)
    assert [(row["Asset"], row["Count"]) for row in rows if "Asset" in row] == [("Outside", "23")]
    for name in ("stest1.txt", "stest2.txt"):
        path = "capture.blob!/encrypted.rar!/" + name
        physical = [row for row in rows if row.get("Source") == path]
        assert [(row["Ligne"], row["Texte brut"], row["Famille"]) for row in physical] == [
            (str(number + 1), f"{number:03d}", "Journaux et connexions") for number in range(512)
        ]
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    assert hashlib.sha256(fixture.read_bytes()).hexdigest() == fixture_digest
