"""Independent data-oracle checks of CSV records, codecs and every ingestion path."""

import csv
import hashlib
import io

import duckdb
import pytest

from fireblade.core import csv_chunks
from fireblade.core.engine import Case
from fireblade.core.errors import OperationCancelled
from fireblade.core.settings import Settings


def csv_bytes(headers, rows, *, delimiter=",", codec="utf-8", newline="\r\n", leading=0):
    stream = io.StringIO(newline="")
    stream.write(newline * leading)
    writer = csv.writer(stream, delimiter=delimiter, lineterminator=newline, quoting=csv.QUOTE_ALL)
    writer.writerow(headers)
    writer.writerows(rows)
    return stream.getvalue().encode(codec)


def all_events(case):
    return case.db.execute("SELECT * FROM events ORDER BY __row_id").fetchall()


def open_case(tmp_path, name="analysis"):
    return Case(tmp_path / (name + ".timeline"), settings=Settings(memory_mb=256, threads=1))


@pytest.mark.parametrize("separator", [",", ";", "\t", "|"])
@pytest.mark.parametrize(
    "codec,bom,selection,expected_encoding",
    [
        ("utf-8", b"", "auto", "utf-8"),
        ("utf-8", b"\xef\xbb\xbf", "auto", "utf-8"),
        ("utf-16-le", b"\xff\xfe", "auto", "utf-16"),
        ("utf-16-be", b"\xfe\xff", "auto", "utf-16"),
        ("utf-32-le", b"\xff\xfe\x00\x00", "auto", "utf-32"),
        ("utf-32-be", b"\x00\x00\xfe\xff", "auto", "utf-32"),
        ("cp1252", b"", "cp1252", "cp1252"),
        ("latin-1", b"", "latin-1", "latin-1"),
    ],
)
def test_values_and_duplicate_headers_survive_every_csv_codec_and_dialect(
    tmp_path, separator, codec, bom, selection, expected_encoding
):
    source = tmp_path / ("acquisition.tsv" if separator == "\t" else "acquisition.csv")
    rows = [
        ["0001", "Élève", f'left{separator}right "quoted"\r\ncontinued', "", "9007199254740993"],
        ["0002", "Málaga", "  exact spaces  ", "NULL", "0"],
        ["0003", "André", "", "", ""],
    ]
    payload = bom + csv_bytes(
        ["ID", "id", "Description", "", "__row_id"], rows, delimiter=separator, codec=codec
    )
    source.write_bytes(payload)
    case = open_case(tmp_path)
    try:
        info = case.import_csv(source, delimiter=separator, encoding=selection)
        assert case.headers == ["ID", "id_1", "Description", "column3", "__row_id"]
        assert all_events(case) == [
            (
                1,
                "0001",
                "Élève",
                f'left{separator}right "quoted"\r\ncontinued',
                None,
                "9007199254740993",
            ),
            (2, "0002", "Málaga", "  exact spaces  ", "NULL", "0"),
            (3, "0003", "André", None, None, None),
        ]
        assert info["rows"] == 3
        assert info["delimiter"] == separator and info["encoding"] == expected_encoding
        assert info["sha256"] == hashlib.sha256(payload).hexdigest()
        assert info["size"] == len(payload)
    finally:
        case.close()
    reopened = open_case(tmp_path)
    try:
        assert all_events(reopened)[0][1:3] == ("0001", "Élève")
        assert reopened.info == info
    finally:
        reopened.close()
    assert source.read_bytes() == payload


def force_mode(case, monkeypatch, mode):
    """Only simulate the resource/path selection; all CSV decoding and SQL are real."""
    if mode in ("single-pass", "chunks"):
        monkeypatch.setattr(csv_chunks, "CHUNK_BYTES", 8)
    if mode == "chunks":
        monkeypatch.setattr(Case, "single_pass_limit", lambda self: 0)
    if mode == "fallback":
        native = case.db

        class ExhaustedSample:
            def __getattr__(self, name):
                return getattr(native, name)

            def read_csv(self, *args, **kwargs):
                raise duckdb.OutOfMemoryException("CSV probe cannot fit the configured budget")

        case.db = ExhaustedSample()
        return native
    return case.db


@pytest.mark.parametrize("mode", ["native", "single-pass", "chunks", "fallback"])
@pytest.mark.parametrize(
    "codec,line_end", [("utf-8", "\n"), ("utf-8-sig", "\r\n"), ("utf-16", "\r"), ("utf-32", "\n")]
)
def test_leading_physical_blank_records_never_create_an_event_or_hide_the_header(
    tmp_path, monkeypatch, mode, codec, line_end
):
    source = tmp_path / "blank.csv"
    data = "ID;Description" + line_end
    data += '001;"first line\r\nsecond line"' + line_end
    data += line_end + "002;ordinary" + line_end + ";" + line_end
    payload = (line_end * 2 + data).encode(codec)
    source.write_bytes(payload)
    case = open_case(tmp_path)
    native = force_mode(case, monkeypatch, mode)
    try:
        info = case.import_csv(
            source,
            delimiter=";",
            encoding="auto",
            provenance={"artifact": "O'Neil notes.csv", "parser": "Audit fixture"},
        )
        assert case.headers == ["ID", "Description", "Fireblade_ArtifactSource", "Fireblade_Parser"]
        assert all_events(case) == [
            (1, "001", "first line\r\nsecond line", "O'Neil notes.csv", "Audit fixture"),
            (2, "002", "ordinary", "O'Neil notes.csv", "Audit fixture"),
            (3, None, None, "O'Neil notes.csv", "Audit fixture"),
        ]
        assert info["rows"] == 3
    finally:
        case.db = native
        case.close()
    assert source.read_bytes() == payload
    assert not list(tmp_path.glob(".fireblade-import-*"))


@pytest.mark.parametrize("mode", ["native", "single-pass", "chunks", "fallback"])
def test_single_column_skips_only_physical_blanks_and_keeps_explicit_empty_field(
    tmp_path, monkeypatch, mode
):
    source = tmp_path / "single.csv"
    payload = b'Name\n\n"A"\n""\n\n"  "\n"B"\n\n'
    source.write_bytes(payload)
    case = open_case(tmp_path)
    native = force_mode(case, monkeypatch, mode)
    try:
        info = case.import_csv(source, delimiter=",")
        assert info["headers"] == ["Name"]
        assert all_events(case) == [(1, "A"), (2, None), (3, "  "), (4, "B")]
        assert info["rows"] == 4
    finally:
        case.db = native
        case.close()
    assert source.read_bytes() == payload


@pytest.mark.parametrize("separator", [";", "\t", "|"])
@pytest.mark.parametrize("mode", ["native", "fallback"])
def test_long_quoted_first_cell_does_not_confuse_automatic_separator(
    tmp_path, monkeypatch, separator, mode
):
    source = tmp_path / "description.csv"
    description = "first line\n" + "é" * 66000
    stream = io.StringIO(newline="")
    csv.writer(stream, delimiter=separator).writerows(
        [["Description", "ID"], [description, "001"], ["other", "002"]]
    )
    payload = stream.getvalue().encode()
    source.write_bytes(payload)
    case = open_case(tmp_path)
    native = force_mode(case, monkeypatch, mode)
    try:
        info = case.import_csv(source)
        assert info["headers"] == ["Description", "ID"]
        assert all_events(case) == [(1, description, "001"), (2, "other", "002")]
    finally:
        case.db = native
        case.close()
    assert source.read_bytes() == payload


@pytest.mark.parametrize("separator", [",", ";", "\t", "|"])
def test_type_prefixed_csv_column_is_not_a_powershell_preamble(tmp_path, separator):
    source = tmp_path / "survey.csv"
    payload = (f"#TYPE Category{separator}ID\nSample{separator}001\nOther{separator}002\n").encode()
    source.write_bytes(payload)
    case = open_case(tmp_path)
    try:
        info = case.import_csv(source, delimiter=separator)
        assert info["headers"] == ["#TYPE Category", "ID"]
        assert all_events(case) == [(1, "Sample", "001"), (2, "Other", "002")]
    finally:
        case.close()
    assert source.read_bytes() == payload


@pytest.mark.parametrize("codec", ["utf-8-sig", "utf-16", "utf-32"])
def test_actual_powershell_preamble_preserves_header_and_type_like_data(tmp_path, codec):
    source = tmp_path / "export.csv"
    payload = (
        "#TYPE System.Management.Automation.PSCustomObject\r\n"
        '"ID","Comment"\r\n'
        '"01","#TYPE a regular value"\r\n'
        '"02","Élève"'
    ).encode(codec)
    source.write_bytes(payload)
    case = open_case(tmp_path)
    try:
        info = case.import_csv(source, encoding="auto")
        assert info["headers"] == ["ID", "Comment"]
        assert all_events(case) == [(1, "01", "#TYPE a regular value"), (2, "02", "Élève")]
    finally:
        case.close()
    assert source.read_bytes() == payload


@pytest.mark.parametrize("codec", ["utf-8-sig", "utf-16", "utf-32"])
@pytest.mark.parametrize("text", ["", "\r\n\n", "  \n\t\n"])
def test_bom_and_whitespace_without_a_header_is_not_a_valid_empty_analysis(tmp_path, codec, text):
    source = tmp_path / "empty.csv"
    payload = text.encode(codec)
    source.write_bytes(payload)
    case = open_case(tmp_path)
    try:
        with pytest.raises((ValueError, duckdb.InvalidInputException)):
            case.import_csv(source, encoding="auto")
        assert not case.headers
        assert not case.db.execute("SHOW TABLES").fetchall()
    finally:
        case.close()
    assert source.read_bytes() == payload


@pytest.mark.parametrize("codec", ["utf-8", "utf-16", "utf-32"])
def test_header_only_is_distinct_from_an_empty_source(tmp_path, codec):
    source = tmp_path / "header.csv"
    payload = "\nItem,Code\n".encode(codec)
    source.write_bytes(payload)
    case = open_case(tmp_path)
    try:
        info = case.import_csv(source, encoding="auto")
        assert info["headers"] == ["Item", "Code"]
        assert info["rows"] == 0 and all_events(case) == []
    finally:
        case.close()
    assert source.read_bytes() == payload


def test_ambiguous_width_after_leading_blank_is_rejected_and_can_retry(tmp_path):
    source = tmp_path / "incomplete.csv"
    payload = b"\nID,Value\n01,ok\n02,extra,field\n"
    source.write_bytes(payload)
    case = open_case(tmp_path)
    try:
        with pytest.raises((ValueError, duckdb.InvalidInputException)):
            case.import_csv(source)
        assert not case.headers
        assert not case.db.execute("SHOW TABLES").fetchall()
        good = tmp_path / "good.csv"
        good.write_bytes(b"ID,Value\n01,ok\n")
        assert case.import_csv(good)["rows"] == 1
        assert all_events(case) == [(1, "01", "ok")]
    finally:
        case.close()
    assert source.read_bytes() == payload


def test_checkpointed_import_cancellation_does_not_leave_a_partial_analysis(tmp_path, monkeypatch):
    source = tmp_path / "small-checkpointed.csv"
    payload = csv_bytes(["ID", "Text"], [[str(i), "ordinary note"] for i in range(30)])
    source.write_bytes(payload)
    # Scale the existing checkpoint boundary down without changing the real CSV/DB operations.
    monkeypatch.setattr(csv_chunks, "CHUNK_BYTES", 64)
    monkeypatch.setattr(Case, "huge_threshold", lambda self: 0)
    case = open_case(tmp_path)
    observed = []

    def stop(message):
        if message.endswith(" enregistrements écrits…"):
            observed.append(case.db.execute("SELECT count(*) FROM events").fetchone()[0])
            case.interrupt()

    try:
        with pytest.raises(OperationCancelled):
            case.import_csv(source, delimiter=",", progress=stop)
        assert observed and 0 < observed[0] < 30
        assert case.headers == []
        assert case.db.execute("SHOW TABLES").fetchall() == []
        # A cancelled import cannot poison a clean retry in the same destination.
        info = case.import_csv(source, delimiter=",")
        assert info["rows"] == 30
        assert all_events(case) == [(i + 1, str(i), "ordinary note") for i in range(30)]
    finally:
        case.close()
    assert source.read_bytes() == payload
    assert not list(tmp_path.glob(".fireblade-import-*"))


def test_fallback_after_native_sniff_memory_exhaustion_uses_complete_header(tmp_path):
    source = tmp_path / "large-first-cell.tsv"
    description = "first line\n" + "é" * 66000
    stream = io.StringIO(newline="")
    stream.write("\r\n")
    csv.writer(stream, delimiter="\t").writerows(
        [["Description", "ID"], [description, "001"], ["second", "002"]]
    )
    payload = stream.getvalue().encode()
    source.write_bytes(payload)
    case = open_case(tmp_path)
    native = case.db

    class ExhaustedSniff:
        def __getattr__(self, name):
            return getattr(native, name)

        def execute(self, sql, *args, **kwargs):
            if "sniff_csv(" in sql:
                raise duckdb.OutOfMemoryException("native sniff does not fit")
            return native.execute(sql, *args, **kwargs)

        def read_csv(self, *args, **kwargs):
            raise duckdb.OutOfMemoryException("native probe does not fit")

    case.db = ExhaustedSniff()
    try:
        info = case.import_csv(source)
        assert info["headers"] == ["Description", "ID"]
        assert all_events(case) == [(1, description, "001"), (2, "second", "002")]
    finally:
        case.db = native
        case.close()
    assert source.read_bytes() == payload


@pytest.mark.parametrize("mode", ["native", "fallback"])
def test_incomplete_multicolumn_rows_never_become_a_different_single_column(
    tmp_path, monkeypatch, mode
):
    source = tmp_path / "incomplete.csv"
    source.write_text("ID,Value\n001\n002\n", encoding="utf-8")
    case = open_case(tmp_path)
    native = force_mode(case, monkeypatch, mode)
    try:
        with pytest.raises((ValueError, duckdb.Error)):
            case.import_csv(source)
        assert not case.info
    finally:
        case.db = native
        case.close()


def test_low_memory_fallback_keeps_native_normalized_duplicate_and_empty_headers(
    tmp_path, monkeypatch
):
    source = tmp_path / "duplicates.csv"
    payload = csv_bytes(
        ["Id", "ID", "", "Description"],
        [["0001", "0002", "", 'a,b\r\n"quoted"'], ["0003", "", "x", ""]],
    )
    source.write_bytes(payload)
    case = open_case(tmp_path)
    native = case.db

    class ExhaustedCreate:
        def __init__(self, relation):
            self.relation = relation

        def __getattr__(self, name):
            return getattr(self.relation, name)

        def project(self, *args, **kwargs):
            return ExhaustedCreate(self.relation.project(*args, **kwargs))

        def create(self, *args, **kwargs):
            raise duckdb.OutOfMemoryException("native table creation does not fit")

    class Connection:
        def __getattr__(self, name):
            return getattr(native, name)

        def read_csv(self, *args, **kwargs):
            return ExhaustedCreate(native.read_csv(*args, **kwargs))

    case.db = Connection()
    # Keep the already-established native schema but force the true insertion
    # fallback when the native table creation runs out of memory.
    monkeypatch.setattr(Case, "_import_wide", lambda *args, **kwargs: False)
    try:
        info = case.import_csv(source, delimiter=",")
        assert info["headers"] == ["Id", "ID_1", "column2", "Description"]
        assert all_events(case) == [
            (1, "0001", "0002", None, 'a,b\r\n"quoted"'),
            (2, "0003", None, "x", None),
        ]
    finally:
        case.db = native
        case.close()
    assert source.read_bytes() == payload
