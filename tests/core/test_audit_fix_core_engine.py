"""Regressions for analytical population, evidence identity, styling and ordering."""

import csv
from contextlib import ExitStack, closing
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from fireblade.core.engine import Case
from fireblade.core.filter_text import parse_filter
from fireblade.core.findings import MAX_SAMPLES, group_alerts, group_alerts_sql
from fireblade.core.models import Filter, FilterGroup, FormatRule, View
from fireblade.core.sparse_union import FORMAT, physical_schema
from fireblade.core.visual_bounds import resolve_rules


@pytest.fixture
def import_case(tmp_path):
    with ExitStack() as stack:

        def create(headers, rows, **options):
            source = tmp_path / "source.csv"
            with source.open("w", newline="", encoding="utf-8") as stream:
                writer = csv.writer(stream)
                writer.writerow(headers)
                writer.writerows(rows)
            case = stack.enter_context(closing(Case(tmp_path / "analysis.timeline")))
            case.import_csv(source, delimiter=",", **options)
            return case

        yield create


_ALERT_HEADER = [
    "Timestamp",
    "RuleTitle",
    "Level",
    "Computer",
    "Channel",
    "RuleID",
    "EventID",
    "Details",
]


def alert(stamp, event_id, channel="System", rule="r1", detail=""):
    return (stamp, "Observation", "high", "PC1", channel, rule, event_id, detail)


_ALERTS = [
    alert("2026-01-01T10:02:00Z", "20", detail="second"),
    alert("2026-01-01T14:00:00Z", "30", detail="later"),
    alert("invalid", "40", detail="undated"),
    alert("2026-01-01T10:00:00Z", "10", detail="first"),
]


@pytest.mark.parametrize("iterable", [list, iter])
def test_ce01_python_bursts_keep_each_row_and_its_metadata(iterable):
    rows = iterable(dict(zip(_ALERT_HEADER, row)) for row in _ALERTS)
    groups, incidents = group_alerts(rows)
    assert sum(incident.hits for incident in incidents) == 4
    assert [(g.start, g.count, g.samples, set(g.event_ids), g.details) for g in groups] == [
        (datetime(2026, 1, 1, 10, tzinfo=UTC), 2, [3, 0], {"10", "20"}, "first"),
        (datetime(2026, 1, 1, 14, tzinfo=UTC), 1, [1], {"30"}, "later"),
        (None, 1, [2], {"40"}, "undated"),
    ]


@pytest.mark.parametrize("mode", ["python", "sql"])
def test_ce02_finding_key_distinguishes_channel_and_rule(mode, import_case):
    stamp = "2026-01-01T10:00:00Z"
    rows = [alert(stamp, "1"), alert(stamp, "2", "Security"), alert(stamp, "3", rule="r2")]
    if mode == "sql":
        case = import_case(_ALERT_HEADER, rows)
        groups, _ = group_alerts_sql(case)
    else:
        groups, _ = group_alerts(dict(zip(_ALERT_HEADER, row)) for row in rows)
    assert len(groups) == 3
    assert len({group.key for group in groups}) == 3


def test_ce02_scope_keys_by_origin():
    rows = [dict(zip(_ALERT_HEADER, _ALERTS[0]))]
    first = group_alerts(rows, source_identity="analysis-A")[0][0]
    second = group_alerts(rows, source_identity="analysis-B")[0][0]
    repeated = group_alerts(rows, source_identity="analysis-A")[0][0]
    assert first.key != second.key
    assert first.key == repeated.key


def test_ce03_sql_bursts_keep_every_event_id_and_representative_detail(import_case):
    rows = _ALERTS + [alert("2026-01-01T10:03:00Z", "10 ¦ 50")]
    case = import_case(_ALERT_HEADER, rows)
    groups, _ = group_alerts_sql(case)
    assert [(g.count, g.samples, set(g.event_ids), g.details) for g in groups] == [
        (3, [4, 1, 5], {"10", "20", "50"}, "first"),
        (1, [2], {"30"}, "later"),
        (1, [3], {"40"}, "undated"),
    ]


def test_ce03_sql_samples_bounded_without_losing_count(import_case):
    rows = [alert("2026-01-01T10:00:00Z", str(i)) for i in range(MAX_SAMPLES + 5)]
    case = import_case(_ALERT_HEADER, rows)
    [group], _ = group_alerts_sql(case)
    assert group.count == MAX_SAMPLES + 5
    assert group.samples == list(range(1, MAX_SAMPLES + 1))
    assert set(group.event_ids) == {str(i) for i in range(MAX_SAMPLES + 5)}


@pytest.mark.parametrize(
    "criterion, expected",
    [
        ("[N] = 10", [1, 2, 3, 4]),
        ("[N] <> 10", [5]),
        ("[N] In (10)", [1, 2, 3, 4]),
        ("[N] In (10, 'other')", [1, 2, 3, 4, 7]),
        ("[N] = '10'", [1]),
        ("[N] = 10m", [1, 2, 3, 4]),
        ("[Time] In (#2026-01-01T10:00:00Z#)", [1, 2]),
        ("[Time] = #2026-01-01T10:00:00Z#", [1, 2]),
    ],
)
def test_ce04_literal_types_preserved_in_text_filter(criterion, expected, import_case):
    case = import_case(
        ["N", "Time"],
        [
            ("10", "2026-01-01T10:00:00Z"),
            ("010", "2026-01-01T12:00:00+02:00"),
            ("10.0", "2026-01-01T10:01:00Z"),
            ("1e1", ""),
            ("11", "invalid"),
            ("", ""),
            ("other", ""),
        ],
    )
    expression = parse_filter(criterion, case.headers)
    assert [r[0] for r in case.page(View(expression=expression))] == expected


def test_ce05_sparse_page_styles_use_logical_columns(tmp_path):
    with closing(Case(tmp_path / "combined.timeline")) as case:
        case.headers = ["Artefact", "Fichier source", "Parseur", "Event time", "User", "Number"]
        case.info = {"headers": case.headers, "storage_format": FORMAT, "rows": 3}
        schema = ", ".join(f"{name} {kind}" for name, kind in physical_schema())
        case.db.execute("CREATE TABLE events (" + schema + ")")
        case.db.execute(
            "INSERT INTO events VALUES "
            "(1,'Report','s.csv','CSV',NULL,MAP([4,5],['alice','10'])), "
            "(2,'Report','s.csv','CSV',NULL,MAP([4,5],['bob','20'])), "
            "(3,'Report','s.csv','CSV',NULL,MAP([5],['30']))"
        )
        case.db.execute("CREATE TABLE bookmarks (row_id BIGINT,column_id INTEGER,note VARCHAR)")
        view = View(
            format_rules=[
                FormatRule(condition=FilterGroup("and", [Filter(4, "eq", "alice")]), target=4),
                FormatRule(condition=parse_filter("[Number] > 15", case.headers), target=5),
                FormatRule(target=5, statistic="top", stat_rank="1"),
            ],
        )
        assert case.page_styles(view, case.page(view)) == {1: (0,), 2: (1,), 3: (1, 2)}


def test_ce06_automatic_bounds_on_selected_values(import_case):
    case = import_case(["Name", "Value"], [("A", "10"), ("B", "20"), ("C", "100")])
    rule = FormatRule(target=1, visual="bar", bound_mode="auto")
    for choice, expected in [
        ('["A","B"]', (10, 20)),
        ('["B","C"]', (20, 100)),
        ('["A","B"]', (10, 20)),
    ]:
        view = View(filters=[Filter(0, "one_of", choice)])
        [resolved] = resolve_rules(case, view, [rule])
        assert (Decimal(resolved.minimum), Decimal(resolved.maximum)) == expected


@pytest.mark.parametrize(
    "provenance, headers, values",
    [
        ({}, ["Name", "Value"], ["test", "1"]),
        (
            {"artifact": "Synthetic source"},
            ["Name", "Value", "Fireblade_ArtifactSource"],
            ["test", "1", "Synthetic source"],
        ),
        (
            {"parser": "Synthetic parser"},
            ["Name", "Value", "Fireblade_Parser"],
            ["test", "1", "Synthetic parser"],
        ),
        (
            {"artifact": "Synthetic source", "parser": "Synthetic parser"},
            ["Name", "Value", "Fireblade_ArtifactSource", "Fireblade_Parser"],
            ["test", "1", "Synthetic source", "Synthetic parser"],
        ),
    ],
)
def test_ce12_provenance_columns_match_logical_schema(provenance, headers, values, import_case):
    case = import_case(["Name", "Value"], [("test", "1")], provenance=provenance)
    assert case.headers == headers
    assert case.count(View(filters=[Filter(len(headers) - 1, "eq", values[-1])])) == 1
    path = case.path
    case.close()
    with closing(Case(path, read_only=True)) as reopened:
        assert reopened.headers == headers
        assert list(reopened.page(View())[0][1:]) == values


def test_ce13_grouped_export_uses_parent_before_child_order(import_case, tmp_path):
    case = import_case(
        ["Parent", "Child"], [("A", "x"), ("A", "y"), ("A", "z"), ("B", "x"), ("B", "x")]
    )
    view = View(groups=[0, 1])
    target = tmp_path / "groups.csv"
    case.export(target, view, grouped=True)
    with target.open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.reader(stream)) == [
            ["Parent", "Child", "Count"],
            ["A", "x", "1"],
            ["A", "y", "1"],
            ["A", "z", "1"],
            ["B", "x", "2"],
        ]


def test_h13_reject_note_outside_analysis_schema(import_case):
    case = import_case(["Name", "Value"], [("test", "1")])
    with pytest.raises(ValueError):
        case.set_cell_note(1, 2, "Out of schema")
    assert case.cell_notes() == {}


def test_ce03_sql_without_timestamp_keeps_undated_rows(import_case):
    case = import_case(
        ["RuleTitle", "Level", "Computer", "Channel", "EventID"],
        [
            ("Observation", "High", "PC1", "System", "1"),
            ("observation", "high", "pc1", "system", "2"),
        ],
    )
    [group], _ = group_alerts_sql(case)
    assert group.start is None
    assert group.samples == [1, 2]
    assert group.count == 2
    assert set(group.event_ids) == {"1", "2"}


def test_finding_rows_returns_only_exact_current_group_members(import_case):
    from fireblade.core.findings import finding_rows

    rows = _ALERTS + [alert("2026-01-01T10:01:00Z", "extra", rule="other")]
    case = import_case(_ALERT_HEADER, rows)
    groups, _ = group_alerts_sql(case, source_identity="case-A")
    group = next(g for g in groups if g.count == 2)
    assert finding_rows(case, group, limit=10) == [4, 1]
    with pytest.raises(ValueError):
        finding_rows(case, group, limit=1)


def test_ce12_parser_provenance_survives_schema_probe_memory_fallback(tmp_path):
    import duckdb

    source = tmp_path / "small.csv"
    source.write_text("Name,Value\ntest,1\n")
    with closing(Case(tmp_path / "small.timeline")) as case:
        connection = case.db

        class ProbeFailure:
            def __getattr__(self, name):
                return getattr(connection, name)

            def read_csv(self, *_args, **_kwargs):
                raise duckdb.OutOfMemoryException("CSV sample too large")

        case.db = ProbeFailure()
        case.import_csv(source, delimiter=",", provenance={"parser": "Synthetic parser"})
        assert case.headers == ["Name", "Value", "Fireblade_Parser"]
        assert case.page(View()) == [(1, "test", "1", "Synthetic parser")]


def test_large_finding_scope_is_exact_without_enumerating_every_sample(import_case):
    from fireblade.core.findings import finding_filter

    rows = [alert("2026-01-01T10:00:00Z", "10") for _ in range(MAX_SAMPLES + 1)]
    rows += [alert("2026-01-01T10:00:00Z", "10", "Security"), alert("2026-01-01T14:00:00Z", "10")]
    case = import_case(_ALERT_HEADER, rows)
    groups, _ = group_alerts_sql(case)
    target = next(group for group in groups if group.count == MAX_SAMPLES + 1)
    condition = finding_filter(case, target)
    view = View(filters=[condition])
    assert len(condition.value) < 2048  # independent of the number of records
    assert case.count(view) == 201
    assert [row[0] for row in case.page(view, offset=199, limit=10)] == [200, 201]
    # A filter cannot silently bind to an unrelated analysis identity.
    case.info["sha256"] = "f" * 64
    with pytest.raises(ValueError):
        case.count(view)


def test_python_event_id_zero_is_a_real_observation():
    row = dict(zip(_ALERT_HEADER, _ALERTS[0]))
    row["EventID"] = 0
    [group], _ = group_alerts([row])
    assert group.event_ids == ("0",)
