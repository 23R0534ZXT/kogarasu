"""Archives in a folder: opened, nested ones too, and never at the evidence's expense."""

import gzip
import hashlib
import io
import json
import stat
import struct
import tarfile
import time
import zipfile
from pathlib import Path

import pytest

from fireblade.core import archives
from fireblade.core.errors import OperationCancelled
from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.service import Library

AUTH = b"Nov  1 10:00:01 srv sshd[1]: Failed password for root from 10.0.0.9 port 22 ssh2\n"


def _tar(members):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tarred:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tarred.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def test_a_folder_with_zips_tars_and_nested_archives_is_read_whole(tmp_path):
    folder = tmp_path / "var" / "log"
    (folder / "sub" / "deeper").mkdir(parents=True)
    (folder / "auth.log").write_bytes(AUTH)
    (folder / "sub" / "syslog.1.gz").write_bytes(
        gzip.compress(b"Oct 31 09:00:00 srv kernel: old\n")
    )
    inner = _tar({"inner/messages": b"Nov  2 11:00:00 srv app[9]: in a tar in a zip\n"})
    with zipfile.ZipFile(folder / "sub" / "deeper" / "bundle.zip", "w") as bundle:
        bundle.writestr("nested.tar", inner)
        bundle.writestr("plain/dmesg", "Nov  3 12:00:00 srv kernel: in a zip\n")
    (folder / "plain.tar").write_bytes(
        _tar({"kern.log": b"Nov  5 14:00:00 srv kernel: in a plain tar\n"})
    )
    (folder / "old.tar.gz").write_bytes(
        gzip.compress(_tar({"kern.log": b"Nov  4 13:00:00 srv kernel: in a tgz\n"}))
    )
    root = tmp_path / "cases"
    root.mkdir()
    library = Library(root)
    identifier = InvestigationLibrary(root).create("Archives", "", "linux")["id"]
    result = library.import_source(identifier, folder, organization="files")
    labels = [item["label"] for item in library.case(identifier)["analyses"]]
    assert {"auth.log", "syslog.1.gz", "bundle.zip", "old.tar.gz", "plain.tar"} <= set(labels), (
        labels
    )
    listing = library.imports(identifier)["collections"][0]["files"]
    names = [item["name"] for item in listing]
    assert result["analyses"] >= 5, names
    # the reader that owns a zip or a compressed tar opens what is nested in it
    rows = {
        item["label"]: library.rows(identifier, item["index"], limit=5)["total"]
        for item in library.case(identifier)["analyses"]
    }
    assert rows["bundle.zip"] == 2
    # the evidence folder was not written to
    assert sorted(path.name for path in folder.rglob("*") if path.is_file()) == sorted(
        ["auth.log", "syslog.1.gz", "bundle.zip", "old.tar.gz", "plain.tar"]
    )
    library.close()


def test_a_member_that_climbs_out_or_is_a_link_is_refused_and_reported(tmp_path):
    bad = tmp_path / "bad.tar"
    with tarfile.open(bad, "w") as tarred:
        data = b"x"
        info = tarfile.TarInfo("../escape.txt")
        info.size = 1
        tarred.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("link")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        tarred.addfile(link)
        good = tarfile.TarInfo("ok.log")
        good.size = 1
        tarred.addfile(good, io.BytesIO(b"y"))
    files, problems = archives.extract(bad, tmp_path / "out")
    assert [path.name for path in files] == ["ok.log"]
    assert len(problems) == 2 and not (tmp_path / "escape.txt").exists()


def test_a_spreadsheet_is_not_opened_as_an_archive(tmp_path):
    import openpyxl

    book = tmp_path / "sheet.xlsx"
    workbook = openpyxl.Workbook()
    workbook.active.append(["Asset", "Count"])
    workbook.active.append(["Workstation", 1])
    workbook.save(book)
    workbook.close()
    assert not archives.is_archive(book)


def test_refuse_zip_links_and_duplicate_members_without_overwriting(tmp_path):
    source = tmp_path / "conflicts.zip"
    link = zipfile.ZipInfo("shortcut")
    link.create_system = 3  # Unix file type bits must also be set when running on Windows.
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr(link, "/outside")
        archive.writestr("a.txt", "original")
        archive.writestr("./a.txt", "replacement")
    files, problems = archives.extract(source, tmp_path / "members")
    assert [path.read_text() for path in files] == ["original"]
    assert len(problems) == 2


def test_cancel_inside_zip_member_removes_incomplete_copy(tmp_path):
    source = tmp_path / "large.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("large.txt", b"a" * (3 * 1024 * 1024))
    checks = iter([True, True, False])

    def stop():
        if not next(checks, False):
            raise OperationCancelled()

    with pytest.raises(OperationCancelled):
        archives.extract(source, tmp_path / "members", stop)
    assert not (tmp_path / "members" / "large.txt").exists()


def test_nested_generic_extraction_shares_byte_limit(tmp_path, monkeypatch):
    source = tmp_path / "outer.zip"
    nested = io.BytesIO()
    with zipfile.ZipFile(nested, "w", zipfile.ZIP_DEFLATED) as inner:
        inner.writestr("large.csv", b"host,column\n" * 100)
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("inner.zip", nested.getvalue())
    monkeypatch.setattr(archives, "MAX_BYTES", 1250)
    library = Library(tmp_path / "cases")
    try:
        identifier = library.create_case("Limits", "", "windows")["id"]
        result = library.import_source(identifier, source)
        assert result["analyses"] == 0
        assert result["failed_files"] >= 1
    finally:
        library.close()


def test_archived_evidence_uses_recorded_times_and_never_staging_time(tmp_path):
    source = tmp_path / "captured.zip"
    local = zipfile.ZipInfo("events.csv", date_time=(2021, 6, 4, 12, 0, 0))
    utc = zipfile.ZipInfo("encoded.bin")
    utc.extra = struct.pack("<HHBi", 0x5455, 5, 1, 1609459200)
    ntfs = zipfile.ZipInfo("ntfs.csv")
    ntfs.extra = struct.pack(
        "<HHIHHQQQ", 10, 32, 0, 1, 24, 132539328000000000, 0, 132539328000000000
    )
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr(local, "Host,User\nPC,Ada\n")
        archive.writestr(utc, b"\0" * 250)
        archive.writestr(ntfs, "Host,User\nPC,Wendy\n")
        archive.writestr("kept.tar", _tar({"file.csv": b"Host,User\nPC,Bob\n"}))
    library = Library(tmp_path / "cases")
    try:
        identifier = library.create_case("Archive dates", "", "windows")["id"]
        result = library.import_source(identifier, source)
        report = json.loads((Path(result["collection"]) / "collection.json").read_text())
        members = {entry.get("label"): entry for entry in report["files"]}
        member = members["captured.zip!/events.csv"]
        assert member["modified"] is None and member["created"] is None
        assert member["archive_modified_local"] == "2021-06-04T12:00:00"
        assert (
            members["captured.zip!/kept.tar!/file.csv"]["modified"] == "1970-01-01T00:00:00+00:00"
        )
        assert members["captured.zip!/encoded.bin"]["modified"] == "2021-01-01T00:00:00+00:00"
        assert members["captured.zip!/ntfs.csv"]["created"] == "2021-01-01T00:00:00+00:00"
        inventory = (
            Path(result["collection"]) / "results/inventory/Files inventory.csv"
        ).read_text()
        assert "2021-01-01T00:00:00+00:00" in inventory
    finally:
        library.close()


def test_timeline_dates_a_binary_from_its_zip_local_time_in_the_source_zone(tmp_path):
    from fireblade.core.timeline import utc_label

    source = tmp_path / "capture.zip"
    local_time = (2021, 6, 4, 12, 0, 0)
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr(zipfile.ZipInfo("opaque.bin", date_time=local_time), b"\0" * 250)
        archive.writestr(
            zipfile.ZipInfo("records.csv", date_time=local_time), "Host,User\nPC,Ada\n"
        )
    library = Library(tmp_path / "cases")
    try:
        identifier = library.create_case("ZIP local timestamps", "", "windows")["id"]
        library.import_source(identifier, source)
        analyses = library.case(identifier)["analyses"]
        inventory = next(item for item in analyses if "inventory" in item["label"].lower())
        index = inventory["index"]
        payload = library.timeline(
            identifier, dates={str(index): {"timezone": "Europe/Paris"}}, include_undated=True
        )
        dated = [row for row in payload["rows"] if row[2] is not None]
        assert len(dated) == 1, payload["sources"]
        row = dated[0]
        assert (row[0], utc_label(row[2]), row[3], row[7], row[8]) == (
            index,
            "2021-06-04 10:00:00 UTC",
            "2021-06-04T12:00:00",
            True,
            "Archive modified (local)",
        )
        assert any(row[0] != index and row[2] is None for row in payload["rows"])
    finally:
        library.close()


def test_an_archive_no_log_reader_owns_is_opened_and_its_members_read(tmp_path):
    folder = tmp_path / "export"
    folder.mkdir()
    with zipfile.ZipFile(folder / "tables.zip", "w") as bundle:
        bundle.writestr("a/events.csv", "Time,User\n2026-11-01T10:00:00Z,alice\n")
        bundle.writestr("b/more.csv", "Time,User\n2026-11-02T10:00:00Z,bob\n")
    root = tmp_path / "cases"
    root.mkdir()
    library = Library(root)
    identifier = InvestigationLibrary(root).create("Zip of tables", "", "windows")["id"]
    try:
        library.import_source(identifier, folder, organization="files")
        analyses = library.case(identifier)["analyses"]
        observed = {}
        for index, analysis in enumerate(analyses):
            data = library.rows(identifier, index)
            observed[analysis["label"]] = [row[2] for row in data["rows"]]
        assert observed == {"events.csv": ["alice"], "more.csv": ["bob"]}
        names = {item["name"] for item in library.imports(identifier)["collections"][0]["files"]}
        assert {"tables.zip!/a/events.csv", "tables.zip!/b/more.csv"} <= names
    finally:
        library.close()


def test_import_recognizes_archive_contents_even_when_extensions_are_missing(tmp_path):
    folder = tmp_path / "capture"
    folder.mkdir()
    nested_tar = _tar({"subfolder/inventory.csv": b"Asset,State\nWorkstation,Reviewed\n"})
    source = folder / "archive-without-extension"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("nested/archive-without-extension", nested_tar)
        archive.writestr("other.csv", b"Asset,State\nServer,Checked\n")
    root = tmp_path / "cases"
    library = Library(root)
    identifier = InvestigationLibrary(root).create("Archive content", "", "windows")["id"]
    try:
        preview = library.preview_source(source, identifier=identifier)
        assert preview["kind"] == "archive"
        result = library.import_source(identifier, folder, organization="files")
        assert result["analyses"] == 2
        labels = [item["label"] for item in library.case(identifier)["analyses"]]
        assert any("inventory.csv" in label for label in labels)
        assert any("other.csv" in label for label in labels)
    finally:
        library.close()


def test_grouping_uploaded_archives_keeps_duplicate_compound_filenames(tmp_path):
    library = Library(tmp_path / "cases")
    identifier = library.create_case("Identical archive names")["id"]
    evidence = library.library.folder(identifier) / "evidence"
    name = "catscale_TRAINING-20260729-1644.tar.gz"
    sources = []
    markers = ["separate-acquisition-north", "separate-acquisition-south"]
    for index, marker in enumerate(markers):
        source = evidence / f"capture-{index}" / name
        source.parent.mkdir(parents=True)
        source.write_bytes(
            gzip.compress(_tar({"auth.log": f"Nov 1 10:00:01 srv app[1]: {marker}\n".encode()}))
        )
        sources.append(source)
    fingerprints = {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in sources}
    try:
        # The background selection used to copy into a new staging tree. It
        # now groups the original paths, preserving names and companions.
        job = library.start_import_job(identifier, sources, organization="files")["job"]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            state = library.import_job(job)
            if state["finished"]:
                break
            time.sleep(0.025)
        assert state["status"] == "complete", state
        [receipt] = library.imports(identifier, reader_details=True)["collections"]
        assert {
            item["path"]: item["sha256"]
            for item in receipt["files"]
            if item["path"] in fingerprints
        } == fingerprints
        analyses = library.case(identifier)["analyses"]
        assert len(analyses) == 2
        values = [
            str(value)
            for analysis in analyses
            for row in library.rows(identifier, analysis["index"], groups=[], limit=20)["rows"]
            for value in row
        ]
        assert all(any(marker in value for value in values) for marker in markers)
        assert {
            str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in sources
        } == fingerprints
        assert sorted(evidence.iterdir()) == [path.parent for path in sources]
    finally:
        library.close()


def test_archive_signature_takes_priority_over_a_misleading_collection_filename(tmp_path):
    source = tmp_path / "catscale_TRAINING-20260729-1644.tar.gz"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("inventory.csv", "Asset,State\nWorkstation,Reviewed\n")
    library = Library(tmp_path / "cases")
    identifier = library.create_case("Archive signature")["id"]
    try:
        preview = library.preview_source(source, identifier=identifier)
        assert preview["kind"] == "archive" and preview["archive_format"] == "zip"
        assert not preview["readers"], "the misleading name must not force the CatScale TAR reader"
        result = library.import_source(identifier, source)
        assert result["analyses"] == 1
        assert "inventory.csv" in library.case(identifier)["analyses"][0]["label"]
    finally:
        library.close()


def test_truncated_unnamed_compressed_file_does_not_interrupt_other_evidence(tmp_path):
    folder = tmp_path / "capture"
    folder.mkdir()
    # An ordinary interrupted transfer: the gzip header is incomplete.
    (folder / "incomplete").write_bytes(b"\x1f\x8b\x08")
    (folder / "inventory.csv").write_text("Asset,State\nWorkstation,Reviewed\n")
    library = Library(tmp_path / "cases")
    identifier = library.create_case("Partial transfer")["id"]
    try:
        assert archives.archive_kind(folder / "incomplete") == "gzip"
        result = library.import_source(identifier, folder, organization="files")
        assert result["status"] == "complete_with_warnings"
        receipt = next(
            item
            for item in library.collection_files(identifier)["files"]
            if item["name"] == "incomplete"
        )
        assert receipt["status"] == "attention"
        assert any(
            "inventory.csv" in item["label"] for item in library.case(identifier)["analyses"]
        )
    finally:
        library.close()


def test_standalone_compression_streams_dispatch_their_inner_csv(tmp_path):
    import bz2
    import lzma

    import lz4.frame
    import zstandard

    folder = tmp_path / "capture"
    folder.mkdir()
    for suffix, compressor in (
        ("gz", gzip.compress),
        ("bz2", bz2.compress),
        ("xz", lzma.compress),
        ("zst", zstandard.ZstdCompressor().compress),
        ("lz4", lz4.frame.compress),
    ):
        data = f"Asset,Count\nFixture-{suffix},42\n".encode()
        (folder / f"table-{suffix}.csv.{suffix}").write_bytes(compressor(data))
    library = Library(tmp_path / "cases")
    identifier = library.create_case("Compressed streams")["id"]
    try:
        assert all(archives.archive_kind(source) for source in folder.iterdir())
        result = library.import_source(identifier, folder, organization="files")
        assert result["analyses"] == 5
        labels = [item["label"] for item in library.case(identifier)["analyses"]]
        assert all(".csv" in label for label in labels)
    finally:
        library.close()


def test_compressed_stream_limit_leaves_no_partial_output(tmp_path, monkeypatch):
    source = tmp_path / "table.csv.gz"
    source.write_bytes(gzip.compress(b"Asset,Count\nFixture,42\n"))
    monkeypatch.setattr(archives, "MAX_BYTES", 8)
    files, problems = archives.extract(source, tmp_path / "out")
    assert not files and problems and not list((tmp_path / "out").iterdir())


def test_recognised_damaged_archive_is_reported_without_losing_sibling(tmp_path):
    folder = tmp_path / "capture"
    folder.mkdir()
    (folder / "unavailable.7z").write_bytes(b"7z\xbc\xaf\x27\x1c" + b"fixture")
    (folder / "data.csv").write_text("Asset,Count\nFixture,42\n")
    library = Library(tmp_path / "cases")
    identifier = library.create_case("Unsupported archive format")["id"]
    try:
        preview = library.preview_source(folder / "unavailable.7z")
        assert preview["archive_format"] == "7zip"
        result = library.import_source(identifier, folder)
        assert result["status"] == "complete_with_warnings" and result["analyses"] == 1
        report = library.collection_files(identifier)["files"]
        entry = next(x for x in report if "unavailable.7z" in x["name"])
        assert entry["status"] == "attention" and "could not be opened" in entry["reason"]
    finally:
        library.close()


def test_generic_archive_keeps_timestamped_posix_member(tmp_path):
    import os

    if os.name == "nt":
        pytest.skip("Windows does not support colons in ordinary filenames")
    source = tmp_path / "capture.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("nested/report_2026-07-29T05:18:13Z.csv", "Asset,Count\nFixture,42\n")
    files, problems = archives.extract(source, tmp_path / "out")
    assert len(files) == 1 and not problems
    assert files[0].name == "report_2026-07-29T05:18:13Z.csv"
