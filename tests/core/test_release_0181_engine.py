"""Independent release scenarios crossing readers, views and exported evidence."""

import csv
import json
from contextlib import closing

import pytest

from fireblade.core import csv_chunks, generic_files
from fireblade.core.engine import Case
from fireblade.core.errors import OperationCancelled
from fireblade.core.filter_text import parse_filter
from fireblade.core.models import Filter, SortKey, View
from fireblade.core.settings import Settings


def _csv(path):
    with path.open(encoding="utf-8-sig", newline="") as incoming:
        return list(csv.reader(incoming))


@pytest.mark.parametrize("chunked", [False, True])
def test_utf32_unicode_null_numeric_view_and_annotated_export_roundtrip(
    tmp_path, monkeypatch, chunked
):
    # Catches altered Unicode/NUL cells, numeric float rounding, lost view ordering,
    # and annotation headers that overwrite an existing source column.
    if chunked:
        monkeypatch.setattr(Case, "single_pass_limit", lambda self: 0)
        monkeypatch.setattr(csv_chunks, "CHUNK_BYTES", 64)
    source = tmp_path / "données.csv"
    with source.open("w", encoding="utf-32", newline="") as outgoing:
        csv.writer(outgoing, delimiter=";").writerows(
            [
                ["ID", "Texte", "Nombre", "Fireblade_Note"],
                ["α", "ÉTÉ\x00preuve", "0009007199254740993", ""],
                ["β", "éTé 日本語\nsuite", "2", ""],
                ["γ", "e\u0301té", "10", "0"],
                ["δ", "", "bad", "false"],
            ]
        )
    with closing(Case(tmp_path / "unicode.timeline", memory_mb=128, threads=1)) as case:
        case.import_csv(source, delimiter=";", encoding="auto")
        case.bookmark(2, "確認済み")
        view = View(
            search="été",
            filters=[Filter(2, "ge", "2")],
            sorts=[SortKey(2, "number", True)],
        )
        assert case.page(view) == [
            (1, "α", "ÉTÉ\x00preuve", "0009007199254740993", None),
            (2, "β", "éTé 日本語\nsuite", "2", None),
        ]
        target = tmp_path / "selected.csv"
        receipt = case.export(target, view, columns=[3, 0, 2, 1], include_annotations=True)
        assert receipt["expected"] == receipt["written"] == receipt["verified_rows"] == 2
        assert _csv(target) == [
            [
                "Fireblade_Note",
                "ID",
                "Nombre",
                "Texte",
                "Fireblade_SourceRecord",
                "Fireblade_Bookmarked",
                "Fireblade_Note_2",
            ],
            ["", "α", "0009007199254740993", "ÉTÉ\x00preuve", "1", "False", ""],
            ["", "β", "2", "éTé 日本語\nsuite", "2", "True", "確認済み"],
        ]
    with closing(Case(tmp_path / "roundtrip.timeline", memory_mb=128, threads=1)) as reopened:
        reopened.import_csv(target)
        assert reopened.page(View()) == [
            (1, None, "α", "0009007199254740993", "ÉTÉ\x00preuve", "1", "False", None),
            (2, None, "β", "2", "éTé 日本語\nsuite", "2", "True", "確認済み"),
        ]


def test_jsonl_late_wide_schema_retains_exact_numeric_tokens_in_selected_export(tmp_path):
    # The late fields cross the compact reader's width threshold; the first row
    # must remain present with NULLs while the last numeric token stays lexical.
    source = tmp_path / "late.jsonl"
    late = {f"k{i}": ("終" if i == 1049 else "v") for i in range(1050)}
    source.write_text(
        '{"Anchor":"first","Null":null,"Number":9007199254740993}\n'
        + '{"Anchor":"last","Null":"","Number":1.2300e+4,'
        + json.dumps(late, ensure_ascii=False)[1:]
        + "\n",
        encoding="utf-8",
    )
    output = tmp_path / "reader"
    output.mkdir()
    parsed = generic_files.parse(source, output)
    assert parsed["warnings"] == []
    assert parsed["outputs"][0]["rows"] == 2
    table = parsed["outputs"][0]["csv"]
    with closing(Case(tmp_path / "wide.timeline", memory_mb=128, threads=1)) as case:
        case.import_csv(table, delimiter=",", provenance={"working_path": table, "parser": "Files"})
        assert len(case.headers) == 1054
        assert case.headers[1052:] == ["k1049", "Fireblade_Parser"]
        view = View(
            expression=parse_filter("[Number] >= 10000 And [Null] Is Null", case.headers),
            sorts=[SortKey(2, "number", True)],
        )
        assert [row[0] for row in case.page(view)] == [1, 2]
        target = tmp_path / "wide-selected.csv"
        case.export(target, view, columns=[2, 1052, 0, 1])
        assert _csv(target) == [
            ["Number", "k1049", "Anchor", "Null"],
            ["9007199254740993", "", "first", ""],
            ["1.2300e+4", "終", "last", ""],
        ]
    with closing(Case(tmp_path / "wide-roundtrip.timeline", memory_mb=128, threads=1)) as restored:
        restored.import_csv(target)
        assert restored.page(View()) == [
            (1, "9007199254740993", None, "first", None),
            (2, "1.2300e+4", "終", "last", None),
        ]


def test_cancelled_export_preserves_destination_and_retry_obeys_changed_view(tmp_path, monkeypatch):
    # Cancellation is injected only after the actual CSV writer emitted evidence.
    # It must preserve an earlier export and remove the partial before a retry.
    source = tmp_path / "cancel.csv"
    with source.open("w", encoding="utf-8", newline="") as outgoing:
        csv.writer(outgoing).writerows(
            [["ID", "Payload"], ["1", "é" * 12000], ["2", "日本" * 12000], ["3", "last"]]
        )
    settings = Settings(memory_mb=128, threads=1, export_batch_rows=1)
    target = tmp_path / "result.csv"
    target.write_bytes(b"previous reviewed result\n")
    partial = tmp_path / "result.csv.partial"
    with closing(Case(tmp_path / "cancel.timeline", settings=settings)) as case:
        case.import_csv(source)
        check = case.check_cancelled
        observed_bytes = []

        def cancel_after_emission():
            if partial.exists() and partial.stat().st_size > 10000:
                observed_bytes.append(partial.stat().st_size)
                case.interrupt()
            check()

        monkeypatch.setattr(case, "check_cancelled", cancel_after_emission)
        with pytest.raises(OperationCancelled):
            case.export(target, View())
        assert observed_bytes and observed_bytes[0] > 10000
        assert target.read_bytes() == b"previous reviewed result\n"
        assert not partial.exists()
        monkeypatch.setattr(case, "check_cancelled", check)
        case.export(target, View(filters=[Filter(0, "eq", "3")]), columns=[1, 0])
        assert _csv(target) == [["Payload", "ID"], ["last", "3"]]
        assert not partial.exists()


@pytest.mark.parametrize(
    ("literal", "expected"),
    [
        ("-32768s", 1),
        ("-9223372036854775808L", 2),
        ("-2147483648", 3),
        ("-1.25f", 4),
        ("-1.25d", 4),
        ("-0.0f", 5),
    ],
)
def test_signed_typed_minimum_literals_select_the_exact_source_row(tmp_path, literal, expected):
    # The signed range includes its asymmetric minimum; rejecting the unsigned
    # magnitude before the unary minus makes a valid filter unusable.
    source = tmp_path / "boundaries.csv"
    source.write_text(
        "Number\n-32768\n-9223372036854775808\n-2147483648\n-1.25\n0\n-32767\n",
        encoding="utf-8",
    )
    with closing(Case(tmp_path / "boundaries.timeline", memory_mb=128, threads=1)) as case:
        case.import_csv(source)
        view = View(expression=parse_filter("[Number] = " + literal, case.headers))
        assert [row[0] for row in case.page(view)] == [expected]


@pytest.mark.parametrize(
    "literal", ["32768s", "-32769s", "9223372036854775808L", "-9223372036854775809L", "-1UL"]
)
def test_typed_integer_out_of_range_literals_remain_explicit_errors(literal):
    with pytest.raises(ValueError):
        parse_filter("[Number] = " + literal, ["Number"])


@pytest.mark.parametrize("literal", ["-3.4028234e38f", "-1.7976931348623157e308d"])
def test_unary_float_boundaries_keep_their_negative_sign(tmp_path, literal):
    source = tmp_path / "floating.csv"
    source.write_text("Number\n1\n", encoding="utf-8")
    with closing(Case(tmp_path / "floating.timeline", memory_mb=128, threads=1)) as case:
        case.import_csv(source)
        view = View(expression=parse_filter(literal + " < 0", case.headers))
        assert case.page(view) == [(1, "1")]


@pytest.mark.parametrize("storage", ["native", "chunked", "sparse"])
def test_existing_provenance_named_source_fields_remain_addressable_in_expressions(
    tmp_path, monkeypatch, storage
):
    # A generated reader table can already contain these ordinary source names.
    # Appending provenance must not turn a previously valid source filter ambiguous.
    if storage == "chunked":
        monkeypatch.setattr(Case, "single_pass_limit", lambda self: 0)
        monkeypatch.setattr(csv_chunks, "CHUNK_BYTES", 128)
    width = 1024 if storage == "sparse" else 0
    source = tmp_path / "reader-output.csv"
    with source.open("w", encoding="utf-8", newline="") as outgoing:
        csv.writer(outgoing).writerows(
            [
                [
                    "Fireblade_Parser",
                    "Name",
                    "Fireblade_ArtifactSource",
                    "fireblade_parser_1",
                    "Sequence",
                ]
                + [f"Empty{i}" for i in range(width)],
                ["source-parser-A", "évidence", "original-path-A", "reserved-A", "10"]
                + [""] * width,
                ["source-parser-B", "日本", "original-path-B", "reserved-B", "2"] + [""] * width,
            ]
        )
    analysis = tmp_path / "provenance.timeline"
    provenance = {"artifact": "acquired-path", "parser": "Files"}
    if storage == "sparse":
        provenance["working_path"] = str(source)
    with closing(Case(analysis, memory_mb=128, threads=1)) as case:
        case.import_csv(source, delimiter=",", provenance=provenance)
        cases = [
            (
                "[Fireblade_Parser] = 'source-parser-A'",
                [1],
                [
                    ["source-parser-A", "original-path-A", "acquired-path", "Files", "10"],
                ],
            ),
            (
                "[Fireblade_ArtifactSource] = 'original-path-B'",
                [2],
                [
                    ["source-parser-B", "original-path-B", "acquired-path", "Files", "2"],
                ],
            ),
            (
                "[Fireblade_Parser_2] = 'Files'",
                [2, 1],
                [
                    ["source-parser-B", "original-path-B", "acquired-path", "Files", "2"],
                    ["source-parser-A", "original-path-A", "acquired-path", "Files", "10"],
                ],
            ),
            (
                "[Fireblade_ArtifactSource_1] = 'acquired-path'",
                [2, 1],
                [
                    ["source-parser-B", "original-path-B", "acquired-path", "Files", "2"],
                    ["source-parser-A", "original-path-A", "acquired-path", "Files", "10"],
                ],
            ),
        ]
        for index, (expression, ids, records) in enumerate(cases):
            view = View(
                expression=parse_filter(expression, case.headers), sorts=[SortKey(4, "number")]
            )
            assert [row[0] for row in case.page(view)] == ids
            target = tmp_path / f"provenance-{index}.csv"
            case.export(target, view, columns=[0, 2, width + 5, width + 6, 4])
            assert _csv(target) == [
                [
                    "Fireblade_Parser",
                    "Fireblade_ArtifactSource",
                    "Fireblade_ArtifactSource_1",
                    "Fireblade_Parser_2",
                    "Sequence",
                ],
                *records,
            ]
        assert len(set(name.casefold() for name in case.headers)) == width + 7
    with closing(Case(analysis, read_only=True, memory_mb=128, threads=1)) as reopened:
        assert reopened.headers[:5] == [
            "Fireblade_Parser",
            "Name",
            "Fireblade_ArtifactSource",
            "fireblade_parser_1",
            "Sequence",
        ]
        assert reopened.headers[-2:] == ["Fireblade_ArtifactSource_1", "Fireblade_Parser_2"]
        assert reopened.page(View())[0][1:6] == (
            "source-parser-A",
            "évidence",
            "original-path-A",
            "reserved-A",
            "10",
        )
        assert reopened.page(View())[0][-2:] == ("acquired-path", "Files")


@pytest.mark.parametrize("access", ["read-only", "shared-read", "read-write"])
@pytest.mark.parametrize("has_derived", [False, True])
def test_legacy_provenance_collisions_open_with_stable_names_and_original_indices(
    tmp_path, access, has_derived
):
    # Construct an actual analysis, then restore the duplicated labels emitted
    # by 0.18.0. Physical data, notes and saved ordinal filters are independent
    # of those labels and must keep their original interpretation.
    source = tmp_path / "legacy.csv"
    original = (
        b"Fireblade_Parser,Name,Fireblade_ArtifactSource,Sequence\n"
        b"native-A,alpha,origin-A,10\n"
        b"native-B,beta,origin-B,2\n"
    )
    source.write_bytes(original)
    analysis = tmp_path / "legacy.timeline"
    with closing(Case(analysis, memory_mb=128, threads=1)) as case:
        case.import_csv(source, provenance={"artifact": "collected", "parser": "Files"})
        case.bookmark(2, "keep-row")
        case.set_cell_note(1, 0, "keep-cell")
        case.save_view("ordinal", View(filters=[Filter(0, "eq", "native-A")]))
        if has_derived:
            case.add_derived_columns(
                [dict(name="LegacyDerived", operation="expression", expression="Upper([Name])")]
            )
            derived = [
                dict(name="Fireblade_Parser_1", operation="expression", expression="Upper([Name])")
            ]
            case.db.execute(
                "UPDATE metadata SET value=? WHERE key='derived'", [json.dumps(derived)]
            )
        legacy = dict(case.info)
        legacy["headers"] = [
            "Fireblade_Parser",
            "Name",
            "Fireblade_ArtifactSource",
            "Sequence",
            "Fireblade_ArtifactSource",
            "Fireblade_Parser",
        ]
        encoded = json.dumps(legacy)
        case.db.execute("UPDATE metadata SET value=? WHERE key='source'", [encoded])

    parser_name = "Fireblade_Parser_2" if has_derived else "Fireblade_Parser_1"
    options = {
        "read_only": access == "read-only",
        "shared_read": access == "shared-read",
    }
    for attempt in range(2):
        with closing(Case(analysis, memory_mb=128, threads=1, **options)) as case:
            assert case.headers[:4] == [
                "Fireblade_Parser",
                "Name",
                "Fireblade_ArtifactSource",
                "Sequence",
            ]
            assert case.headers[4:6] == ["Fireblade_ArtifactSource_1", parser_name]
            assert len({name.casefold() for name in case.headers}) == len(case.headers)
            assert case.matches_source_info(legacy)
            assert case.db.execute("SELECT value FROM metadata WHERE key='source'").fetchone() == (
                encoded,
            )
            assert [row[0] for row in case.page(case.view("ordinal"))] == [1]
            source_view = View(
                expression=parse_filter("[Fireblade_Parser] = 'native-A'", case.headers)
            )
            assert [row[0] for row in case.page(source_view)] == [1]
            assert case.bookmarks() == {2: "keep-row"}
            assert case.cell_notes() == {(1, 0): "keep-cell"}
            if has_derived:
                assert case.page(View())[0][7] == "ALPHA"
            view = View(
                expression=parse_filter(f"[{parser_name}] = 'Files'", case.headers),
                sorts=[SortKey(3, "number")],
            )
            assert [row[0] for row in case.page(view)] == [2, 1]
            target = tmp_path / f"legacy-export-{attempt}.csv"
            case.export(target, view, columns=[0, 2, 4, 5, 3])
            assert _csv(target) == [
                [
                    "Fireblade_Parser",
                    "Fireblade_ArtifactSource",
                    "Fireblade_ArtifactSource_1",
                    parser_name,
                    "Sequence",
                ],
                ["native-B", "origin-B", "collected", "Files", "2"],
                ["native-A", "origin-A", "collected", "Files", "10"],
            ]
            if access == "read-write" and attempt == 0:
                case.add_derived_columns(
                    [
                        dict(
                            name="NewDerived",
                            operation="expression",
                            expression=f"Concat([Fireblade_Parser], ':', [{parser_name}])",
                        )
                    ]
                )
                assert case.page(View())[0][-1] == "native-A:Files"
            if access == "read-write" and attempt == 1:
                assert case.page(View())[0][-1] == "native-A:Files"
    assert source.read_bytes() == original
