"""Member integrity, volume identity and optional ZIP codecs on real reader paths."""

import gzip
import io
import lzma
import struct
import subprocess
import zipfile

import pytest

from fireblade.core import archives, catscale, external_archives, linux_logs
from tests.core.test_import_audit_archives import PASSWORD, digest, tar_blob
from tests.core.test_import_audit_archives_external import require
from tests.core.test_import_audit_linux_logs import LINE, SECOND, read_rows


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("events.log", b"\0" + (3 << 24).to_bytes(4, "little") + b"\0" * 19 + b"event data"),
        ("app.customDestinations-ms", struct.pack("<6I", 2, 1, 0, 1, 2, 0xBABFFBAB)),
    ],
)
def test_weak_lzma_header_keeps_ordinary_windows_evidence(tmp_path, name, data):
    source = tmp_path / name
    source.write_bytes(data)
    assert archives.compression_kind(data) is None
    assert archives.archive_kind(source) is None


def test_lzma_probe_accepts_renamed_and_empty_streams_and_preserves_named_damage(tmp_path):
    empty = lzma.compress(b"", format=lzma.FORMAT_ALONE)
    frame = lzma.compress(b"actual compressed data", format=lzma.FORMAT_ALONE)
    source = tmp_path / "source.payload"
    for data in (empty, frame, empty + frame):
        source.write_bytes(data)
        assert archives.compression_kind(data) == "lzma"
        assert archives.archive_kind(source) == "lzma"
    damaged = tmp_path / "damaged.lzma"
    damaged.write_bytes(b"not compressed data")
    assert archives.archive_kind(damaged) == "lzma"
    assert not archives.is_archive(damaged)


@pytest.mark.parametrize("reader", [linux_logs, catscale])
@pytest.mark.parametrize("selected", [1, 2])
def test_direct_log_reader_assembles_frame_aligned_volume_group(tmp_path, reader, selected):
    require("7zip")
    volumes = [tmp_path / f"auth.log.gz.{part:03d}" for part in (1, 2)]
    for volume, content in zip(volumes, (LINE, SECOND), strict=True):
        volume.write_bytes(gzip.compress(content, mtime=0))
    before = [digest(volume) for volume in volumes]
    output = tmp_path / "out"
    output.mkdir()
    label = "catscale_out/Logs/" + volumes[selected - 1].name
    result = reader.parse(volumes[selected - 1], output, label=label)
    path = f"{label}[entry 1]!/auth.log.gz!/auth.log"
    rows = read_rows(result)
    assert [(row["PID"], row["Source"]) for row in rows] == [("513", path), ("514", path)]
    assert [entry["status"] for entry in result["members"]] == ["archive", "archive", "complete"]
    assert [digest(volume) for volume in volumes] == before


@pytest.mark.parametrize("reader", [linux_logs, catscale])
@pytest.mark.parametrize("outer_kind", ["zip", "tar"])
def test_streamed_nested_volume_parts_have_explicit_disposition(tmp_path, reader, outer_kind):
    require("7zip")
    contents = {
        "host/auth.log.gz.001": gzip.compress(LINE, mtime=0),
        "host/auth.log.gz.002": gzip.compress(SECOND, mtime=0),
        "Logs/syslog": LINE,
    }
    source = tmp_path / ("collect." + outer_kind)
    if outer_kind == "zip":
        with zipfile.ZipFile(source, "w") as archive:
            for name, data in contents.items():
                archive.writestr(name, data)
    else:
        source.write_bytes(tar_blob(contents))
    before = digest(source)
    output = tmp_path / "out"
    output.mkdir()
    result = reader.parse(source, output, label="collect")
    parts = result["members"][1:3]
    assert [(item["path"], item["status"]) for item in parts] == [
        ("collect[entry 1]!/host/auth.log.gz.001", "unsupported"),
        ("collect[entry 2]!/host/auth.log.gz.002", "unsupported"),
    ]
    assert all("volume" in item["reason"].lower() for item in parts)
    assert [(row["PID"], row["Source"]) for row in read_rows(result)] == [
        ("513", "collect[entry 3]!/Logs/syslog")
    ]
    assert result["warnings"] and digest(source) == before


@pytest.mark.parametrize("reader", [linux_logs, catscale])
@pytest.mark.parametrize("method", ["Deflate64", "PPMd"])
def test_nested_external_zip_codec_and_native_sibling_share_log_reader(tmp_path, reader, method):
    require("7zip")
    (tmp_path / "auth.log").write_bytes(LINE * 80)
    inner = tmp_path / "inner.zip"
    subprocess.run(
        [
            external_archives.tool("7zz"),
            "a",
            "-tzip",
            "-mm=" + method,
            "-mmt=1",
            "-mem=AES256",
            "-p" + PASSWORD.decode(),
            str(inner),
            "auth.log",
        ],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        timeout=30,
    )
    with zipfile.ZipFile(inner, "a") as archive:
        archive.writestr("syslog", SECOND)
    outer = tmp_path / "bundle.tar"
    outer.write_bytes(tar_blob({"logs/inner.zip": inner.read_bytes()}))
    before = digest(outer)
    output = tmp_path / "out"
    output.mkdir()
    attempts = []

    def answer(label, retry):
        attempts.append((label, retry))
        return PASSWORD if retry else b"fixture-typing-error"

    result = reader.parse(outer, output, label="bundle", request_password=answer)
    rows = read_rows(result)
    zip_label = "bundle[entry 1]!/logs/inner.zip"
    assert [(row["PID"], row["Source"]) for row in rows] == [
        ("513", zip_label + "[entry 1]!/auth.log")
    ] * 80 + [("514", zip_label + "[entry 2]!/syslog")]
    assert attempts == [(zip_label, False), (zip_label, True)]
    assert not result["warnings"] and digest(outer) == before


@pytest.mark.parametrize("codec", [zipfile.ZIP_STORED, zipfile.ZIP_LZMA])
def test_transfer_error_in_zip_preserves_intact_siblings(tmp_path, codec):
    source = tmp_path / "collect.zip"
    payload = b"".join(f"{i:05d},sample\n".encode() for i in range(1000))
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("before.log", LINE)
        archive.writestr("in-transit.log", payload, compress_type=codec)
        archive.writestr("after.log", SECOND)
    # A short zeroed region in the middle of a transferred regular member.
    with zipfile.ZipFile(source) as archive:
        item = archive.getinfo("in-transit.log")
    with source.open("r+b") as stream:
        stream.seek(item.header_offset + 26)
        filename, extra = struct.unpack("<HH", stream.read(4))
        stream.seek(item.header_offset + 30 + filename + extra + item.compress_size // 2)
        stream.write(bytes(8))
    before = digest(source)
    files, problems = archives.extract(source, tmp_path / "out")
    assert {path.name: path.read_bytes() for path in files} == {
        "before.log": LINE,
        "after.log": SECOND,
    }
    assert len(problems) == 1 and "in-transit.log" in problems[0]
    assert not (tmp_path / "out" / "in-transit.log").exists() and digest(source) == before


@pytest.mark.parametrize("reader", [linux_logs, catscale, archives])
def test_unavailable_decoder_keeps_native_member_and_identifies_dependency(
    tmp_path, reader, monkeypatch
):
    require("7zip")
    (tmp_path / "auth.log").write_bytes(LINE * 80)
    outer = tmp_path / "collect.zip"
    subprocess.run(
        [external_archives.tool("7zz"), "a", "-tzip", "-mm=PPMd", str(outer), "auth.log"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        timeout=30,
    )
    with zipfile.ZipFile(outer, "a") as archive:
        archive.writestr("syslog", SECOND)
    before = digest(outer)
    monkeypatch.setenv("FIREBLADE_ARCHIVE_TOOLS", str(tmp_path / "missing"))
    monkeypatch.setenv("PATH", str(tmp_path / "missing"))
    output = tmp_path / "out"
    output.mkdir()
    if reader is archives:
        files, reasons = archives.extract(outer, output)
        assert [path.read_bytes() for path in files] == [SECOND]
    else:
        result = reader.parse(outer, output, label="Logs/collect")
        assert [(row["PID"], row["Source"]) for row in read_rows(result)] == [
            ("514", "Logs/collect[entry 2]!/syslog"),
        ]
        reasons = [m["reason"] for m in result["members"] if m["status"] == "error"]
    assert len(reasons) == 1 and "7zz" in reasons[0] and "unavailable" in reasons[0]
    assert digest(outer) == before


def encrypted_log(data):
    import pyzipper

    output = io.BytesIO()
    with pyzipper.AESZipFile(output, "w", encryption=pyzipper.WZ_AES) as archive:
        archive.setpassword(PASSWORD)
        archive.writestr("auth.log", data)
    return output.getvalue()


@pytest.mark.parametrize("reader", [linux_logs, catscale])
def test_skip_retry_and_cached_password_across_distinct_nested_paths(tmp_path, reader):
    from fireblade.core.protected_zip import ArchiveCredentialSkipped

    outer = tmp_path / "collect.tar"
    outer.write_bytes(
        tar_blob(
            {
                "Logs/first/group.zip": encrypted_log(LINE),
                "Logs/second/group.zip": encrypted_log(SECOND),
                "Logs/third/group.zip": encrypted_log(LINE),
            }
        )
    )
    before = digest(outer)
    output = tmp_path / "out"
    output.mkdir()
    history = []

    def answer(label, retry):
        history.append((label, retry))
        if "/first/" in label:
            raise ArchiveCredentialSkipped()
        return PASSWORD if retry else b"fixture-typing-error"

    result = reader.parse(outer, output, label="collect", request_password=answer)
    labels = [
        f"collect[entry {i}]!/Logs/{name}/group.zip"
        for i, name in enumerate(("first", "second", "third"), 1)
    ]
    assert [(row["PID"], row["Source"]) for row in read_rows(result)] == [
        ("514", labels[1] + "[entry 1]!/auth.log"),
        ("513", labels[2] + "[entry 1]!/auth.log"),
    ]
    assert history == [(labels[0], False), (labels[1], False), (labels[1], True)]
    skipped = [m for m in result["members"] if m["status"] == "skipped"]
    assert len(skipped) == 1 and skipped[0]["path"] == labels[0] + "[entry 1]!/auth.log"
    assert result["warnings"] and digest(outer) == before


def test_collection_linux_reader_prompts_for_renamed_encrypted_archive(tmp_path):
    from tests.core.test_import_audit_collection import _collection

    source = tmp_path / "collected.payload"
    source.write_bytes(encrypted_log(SECOND))
    before = digest(source)
    collection = _collection(source, tmp_path)
    history = []

    def answer(label, retry):
        history.append((label, retry))
        return PASSWORD

    collection.request_archive_password = answer
    output = tmp_path / "output"
    output.mkdir()
    try:
        result = collection.parse_linux(source, output)
    finally:
        if pool := getattr(collection, "_parse_pool", None):
            pool.close()
    assert [row["PID"] for row in read_rows(result)] == ["514"]
    assert history == [(collection.label_for(source), False)]
    assert digest(source) == before


@pytest.mark.parametrize("reader", [linux_logs, catscale])
def test_cancel_nested_prompt_then_reopen_same_source_with_known_credential(tmp_path, reader):
    from fireblade.core.errors import OperationCancelled

    outer = tmp_path / "bundle.tar"
    outer.write_bytes(tar_blob({"Logs/nested.zip": encrypted_log(LINE)}))
    before = digest(outer)

    def stop(label, retry):
        raise OperationCancelled()

    first = tmp_path / "stopped"
    first.mkdir()
    with pytest.raises(OperationCancelled):
        reader.parse(outer, first, label="bundle", request_password=stop)
    assert not list(first.iterdir()) and digest(outer) == before
    resumed = tmp_path / "resumed"
    resumed.mkdir()
    result = reader.parse(outer, resumed, label="bundle", request_password=lambda *_: PASSWORD)
    assert [(row["PID"], row["Source"]) for row in read_rows(result)] == [
        ("513", "bundle[entry 1]!/Logs/nested.zip[entry 1]!/auth.log"),
    ]
    assert not result["warnings"] and digest(outer) == before


def test_real_xz_rpm_preserves_package_layer_and_exact_regular_file_contents(tmp_path):
    from pathlib import Path

    require("rpm")
    fixture = (
        Path(__file__).parents[1]
        / "fixtures/import-resilience-archives/import-qualification-1.0-1.noarch.rpm"
    )
    source = tmp_path / "capture.payload"
    source.write_bytes(fixture.read_bytes())
    before = digest(source)
    assert before == "4563cc1a7b1191ca0b85299f4cb5669a80e53dcc1f114a91072da186c508a273"
    current = source
    for level, kind in enumerate(("rpm", "xz", "cpio")):
        assert archives.archive_kind(current) == kind
        output = tmp_path / str(level)
        children, reasons = archives.extract(current, output)
        assert not reasons
        if kind == "rpm":
            assert [c.name for c in children] == ["import-qualification-1.0-1.noarch.cpio.xz"]
        elif kind == "xz":
            assert [c.name for c in children] == ["import-qualification-1.0-1.noarch.cpio"]
            assert children[0].read_bytes() == lzma.decompress(current.read_bytes())
        else:
            assert {c.relative_to(output).as_posix(): c.read_bytes() for c in children} == {
                "usr/share/import-qualification/notes.txt": b"ordinary log\n",
                "usr/share/import-qualification/south.csv": b"site,count\nSouth,2\n",
            }
        current = children[0]
    assert digest(source) == before


def test_nested_encrypted_volume_groups_with_same_names_keep_separate_receipts(tmp_path):
    from fireblade.core.protected_zip import ImportPasswords
    from fireblade.web.service import Library

    require("7zip")
    source = tmp_path / "outer.zip"
    groups = {
        "north": (b"North key for this fixture", b"001"),
        "south": (b"South key for this fixture", b"007"),
    }
    expected = {}
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as outer:
        for directory, (password, value) in groups.items():
            folder = tmp_path / directory
            folder.mkdir()
            (folder / "reading.csv").write_bytes(
                b"Code,Region\n" + value + b"," + directory.encode() + b"\n"
            )
            subprocess.run(
                [
                    external_archives.tool("7zz"),
                    "a",
                    "-t7z",
                    "-v64b",
                    "-mmt=1",
                    "-mhe=on",
                    "-p" + password.decode(),
                    str(folder / "records.7z"),
                    "reading.csv",
                ],
                cwd=folder,
                check=True,
                capture_output=True,
                timeout=30,
            )
            # Reverse storage order to simulate separate copies grouped by their field paths.
            for part in sorted(folder.glob("*.7z.*"), reverse=True):
                key = directory + "/" + part.name
                outer.write(part, key)
                expected[key] = digest(part)
    before = digest(source)
    history = []

    def prompt(label, retry):
        history.append(label)
        group = next(group for group in groups if f"!/{group}/" in label)
        return groups[group][0]

    library = Library(tmp_path / "cases")
    try:
        case = library.create_case("Volume group qualification")["id"]
        credentials = ImportPasswords(prompt)
        try:

            def use_credentials(collection):
                collection.request_archive_password = credentials

            result = library.import_source(
                case, source, on_collection=use_credentials, organization="files"
            )
        finally:
            credentials.clear()
        assert result["status"] == "complete" and result["analyses"] == 2
        receipts = library.collection_files(case)["files"]
        volumes = {
            r["name"].rsplit("!/", 1)[-1]: r
            for r in receipts
            if ".7z." in r["name"] and r["name"].rsplit("!/", 1)[-1] in expected
        }
        assert set(volumes) == set(expected)
        assert all(volumes[name]["sha256"] == digest for name, digest in expected.items())
        assert sum(r["status"] == "companion" for r in volumes.values()) == len(expected) - 2
        assert sorted(
            row
            for a in library.case(case)["analyses"]
            for row in library.rows(case, a["index"], limit=5)["rows"]
        ) == [[1, "001", "north"], [1, "007", "south"]]
        assert len(history) == 2 and digest(source) == before
    finally:
        library.close()


@pytest.mark.parametrize("reader", [archives, linux_logs, catscale])
@pytest.mark.parametrize("gzip_frames", [False, True])
def test_concatenated_complete_tar_transfers_have_no_silent_member_loss(
    tmp_path, reader, gzip_frames
):
    first = tar_blob({"Logs/auth.log": LINE})
    second = tar_blob({"Logs/syslog": SECOND})
    if gzip_frames:
        source = tmp_path / "joined.tar.gz"
        source.write_bytes(gzip.compress(first, mtime=0) + gzip.compress(second, mtime=0))
    else:
        source = tmp_path / "joined.tar"
        source.write_bytes(first + second)
    before = digest(source)
    output = tmp_path / "out"
    output.mkdir()
    if reader is archives:
        files, reasons = archives.extract(source, output)
        assert [f.read_bytes() for f in files] == [LINE]
    else:
        result = reader.parse(source, output)
        assert [row["PID"] for row in read_rows(result)] == ["513"]
        reasons = [m["reason"] for m in result["members"] if m["status"] == "error"]
    assert reasons and any("TAR" in reason for reason in reasons)
    assert digest(source) == before


@pytest.mark.parametrize("reader", [archives, linux_logs, catscale])
def test_external_decoder_transfer_failure_keeps_native_sibling_and_emits_no_partial_member(
    tmp_path, reader
):
    require("7zip")
    original = tmp_path / "auth.log"
    original.write_bytes(b"".join(LINE.replace(b"513", str(i).encode()) for i in range(1000)))
    source = tmp_path / "capture.zip"
    subprocess.run(
        [external_archives.tool("7zz"), "a", "-tzip", "-mm=PPMd", str(source), original.name],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        timeout=30,
    )
    with zipfile.ZipFile(source, "a") as archive:
        archive.writestr("syslog", SECOND)
        item = archive.getinfo(original.name)
    with source.open("r+b") as stream:
        stream.seek(item.header_offset + 26)
        filename, extra = struct.unpack("<HH", stream.read(4))
        stream.seek(item.header_offset + 30 + filename + extra + item.compress_size // 2)
        stream.write(bytes(8))
    before = digest(source)
    output = tmp_path / "out"
    output.mkdir()
    if reader is archives:
        paths, diagnostics = archives.extract(source, output)
        assert [p.read_bytes() for p in paths] == [SECOND]
        assert not (output / original.name).exists()
    else:
        result = reader.parse(source, output, label="Logs/capture.zip")
        assert [(row["PID"], row["Source"]) for row in read_rows(result)] == [
            ("514", "Logs/capture.zip[entry 2]!/syslog"),
        ]
        diagnostics = [m["reason"] for m in result["members"] if m["status"] == "error"]
    assert len(diagnostics) == 1 and diagnostics[0]
    assert digest(source) == before


@pytest.mark.parametrize("missing", ["gpg", "age", "age-plugin-batchpass", "openssl"])
def test_unavailable_envelope_decoder_reports_dependency_before_asking_for_credentials(
    tmp_path, missing, monkeypatch
):
    import tempfile
    from pathlib import Path

    from tests.core.test_external_archives import make_age, make_gpg, make_openssl

    if missing == "gpg":
        # GnuPG's Unix-domain socket needs a short path.
        with tempfile.TemporaryDirectory(prefix="krg-") as home:
            source = tmp_path / "capture.gpg"
            folder = Path(home)
            try:
                source.write_bytes(make_gpg(folder, LINE).read_bytes())
            finally:
                subprocess.run(
                    [
                        external_archives.tool("gpgconf"),
                        "--homedir",
                        str(folder / "fixture-keyring"),
                        "--kill",
                        "gpg-agent",
                    ],
                    check=False,
                    capture_output=True,
                )
    elif missing == "openssl":
        source = make_openssl(tmp_path, LINE)
    else:
        source = make_age(tmp_path, LINE)
    before = digest(source)
    limited = tmp_path / "installed"
    limited.mkdir()
    if missing == "age-plugin-batchpass":
        (limited / "age").symlink_to(external_archives.tool("age"))
    monkeypatch.setenv("FIREBLADE_ARCHIVE_TOOLS", str(limited))
    monkeypatch.setenv("PATH", str(limited))
    prompts = []

    def prompt(label, retry, *options):
        prompts.append(label)
        return (b"fixture", "aes256-pbkdf2") if options else b"fixture"

    files, reasons = archives.extract(source, tmp_path / "out", request_password=prompt)
    assert files == [] and len(reasons) == 1
    assert missing in reasons[0] and "unavailable" in reasons[0]
    assert not prompts and digest(source) == before


@pytest.mark.parametrize("reader", [archives, linux_logs, catscale])
@pytest.mark.parametrize("encrypted", [False, True])
def test_writer_zstandard_zip_member_and_stored_sibling(tmp_path, reader, encrypted):
    from pathlib import Path

    if encrypted or getattr(zipfile, "zstd", None) is None:
        require("7zip")
    fixture = "aes-zstd.zip" if encrypted else "zstd.zip"
    source = tmp_path / "capture.zipx"
    source.write_bytes(
        (Path(__file__).parents[1] / "fixtures/import-resilience-archives" / fixture).read_bytes()
    )
    before = digest(source)
    output = tmp_path / "out"
    output.mkdir()
    history = []

    def prompt(label, retry):
        history.append((label, retry))
        return PASSWORD

    if reader is archives:
        files, reasons = archives.extract(source, output, label="capture", request_password=prompt)
        assert not reasons
        assert {file.relative_to(output).as_posix(): file.read_bytes() for file in files} == {
            "Logs/auth.log": LINE * 20,
            "Logs/syslog": SECOND,
        }
    else:
        result = reader.parse(source, output, label="capture", request_password=prompt)
        assert [(row["PID"], row["Source"]) for row in read_rows(result)] == [
            ("513", "capture[entry 1]!/Logs/auth.log")
        ] * 20 + [("514", "capture[entry 2]!/Logs/syslog")]
        assert not result["warnings"]
    assert history == ([("capture", False)] if encrypted else [])
    assert digest(source) == before


@pytest.mark.parametrize("reader", [linux_logs, catscale])
def test_gap_in_direct_log_volume_group_has_no_partial_frame_success(tmp_path, reader):
    require("7zip")
    first = tmp_path / "auth.log.gz.001"
    last = tmp_path / "auth.log.gz.003"
    first.write_bytes(gzip.compress(LINE, mtime=0))
    last.write_bytes(gzip.compress(SECOND, mtime=0))
    before = [digest(first), digest(last)]
    output = tmp_path / "out"
    output.mkdir()
    report = reader.parse(first, output, label="Logs/auth.log.gz.001")
    assert report["outputs"] == []
    assert len(report["members"]) == 1
    entry = report["members"][0]
    assert entry["status"] == "error" and "volume" in entry["reason"].lower()
    assert report["warnings"] and [digest(first), digest(last)] == before
