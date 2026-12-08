"""Regression tests for clocks, graph identity, assistant and portable TLE state."""

import csv
import hashlib
import json
from contextlib import closing
from types import SimpleNamespace

import pytest

from fireblade.core import assistant, attack_graph
from fireblade.core.assistant_history import History
from fireblade.core.case_tools import CaseTools
from fireblade.core.engine import Case
from fireblade.core.ioc_hunt import parse_indicators
from fireblade.core.ioc_results import hunt
from fireblade.core.models import AnalysisSnapshot, Filter, GroupSort, Summary, View
from fireblade.core.settings import Settings
from fireblade.core.tle_layout import read_tle_layout
from fireblade.core.tle_layout_export import write_tle_layout
from fireblade.core.tle_session_export import TleSessionExport
from fireblade.core.workspace_reader import WorkspaceReader


def evidence(tmp_path, headers, rows):
    source = tmp_path / "source.csv"
    with source.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        writer.writerows(rows)
    case = Case(tmp_path / "analysis.timeline")
    case.import_csv(source, delimiter=",")
    return case


def test_ce11_ioc_hits_retain_split_clock_offset_and_fallback(tmp_path):
    with closing(
        evidence(
            tmp_path,
            ["date", "time", "timezone", "DateTime", "Message"],
            [
                ("2026-01-01", "12:34:56.1234567", "+02:00", "", "observed example.org"),
                ("", "", "", "2026-01-01T13:00:00Z", "observed example.org"),
            ],
        )
    ) as case:
        doc = AnalysisSnapshot(str(case.path), case.info, View(), b"")
        reader = WorkspaceReader([doc], active=case)
        with closing(hunt(reader, parse_indicators("example.org"), tmp_path / "hunts")) as store:
            # A usable combined field wins over empty DateTime; the second row
            # uses the full fallback clock exactly as written in the source.
            assert [row[8] for row in store.page()["rows"]] == [
                "2026-01-01 12:34:56.1234567+02:00",
                "2026-01-01T13:00:00Z",
            ]


def group(host):
    return SimpleNamespace(host=host, tactics="", techniques="")


def test_ce15_distinct_machine_labels_do_not_collapse_and_old_tags_route_uniquely():
    graph = attack_graph.build(
        [group("pc1.example"), group("pc1-example")],
        {
            "graph": {
                "nodes": [
                    dict(
                        id="host:pc1-example", kind="host", label="pc1.example", tags=["reviewed"]
                    ),
                ],
                "edges": [],
            }
        },
    )
    hosts = {node["label"]: node for node in graph["nodes"] if node["kind"] == "host"}
    assert set(hosts) == {"pc1.example", "pc1-example"}
    assert hosts["pc1.example"]["id"] != hosts["pc1-example"]["id"]
    assert hosts["pc1.example"]["tags"] == ["reviewed"]
    assert hosts["pc1-example"]["tags"] == []


def test_ce15_ioc_links_to_declared_machine_but_not_same_label_account():
    workspace = {
        "entities": [
            dict(id="a" * 32, kind="machine", label="PC1", hostname="pc1.example"),
            dict(id="b" * 32, kind="account", label="PC1"),
        ],
        "iocs": [dict(kind="domain", value="example.org", machine="PC1", status="confirmed")],
    }
    graph = attack_graph.build([], workspace)
    by_kind = {n["kind"]: n for n in graph["nodes"]}
    assert set(by_kind) == {"host", "account", "ioc"}
    assert {
        "source": by_kind["ioc"]["id"],
        "target": by_kind["host"]["id"],
        "label": "observed on",
    } in graph["edges"]
    assert not any(e["target"] == by_kind["account"]["id"] for e in graph["edges"])


def test_ce16_around_and_sequence_use_utc_instant_not_lexical_clock(tmp_path):
    with closing(
        evidence(
            tmp_path,
            ["Timestamp", "Message", "Computer"],
            [
                ("2026-01-01T12:00:00+02:00", "earliest", "PC1"),
                ("2026-01-01T10:15:00Z", "later", "PC1"),
                ("not a date", "undated", "PC1"),
            ],
        )
    ) as case:
        toolkit = CaseTools(lambda sql, args: case.db.execute(sql, args).fetchall())
        around, count = toolkit.around("PC1", "2026-01-01T10:00:00Z", minutes=5)
        assert count == 1 and "earliest" in around and "later" not in around
        sequence, count = toolkit.sequence("PC1")
        assert count == 3
        assert (
            sequence.index("earliest")
            < sequence.index("later")
            < sequence.index("undated", sequence.index("later"))
        )
        timeline, buckets = toolkit.timeline("PC1")
        assert buckets == 2 and "2026-01-01 10:00" in timeline and "undated" in timeline.casefold()
        invalid, count = toolkit.around("PC1", "not a timestamp")
        assert count == 0 and "invalid" in invalid.casefold()


@pytest.mark.parametrize("tail", [b'{"role":"assistant","text":"partial', b'{"text":"\xe2\x82'])
def test_ce17_interrupted_history_preserves_next_complete_message(tmp_path, tail):
    history = History(tmp_path / "analysis.timeline")
    conversation = history.start("First question")
    history.append(conversation, "user", "First question")
    path = history.folder / (conversation.identifier + ".jsonl")
    with path.open("ab") as stream:
        stream.write(tail)
    reopened = history.load(conversation.identifier)
    assert reopened.pairs() == [("user", "First question")]
    history.append(reopened, "user", "Second question")
    assert history.load(conversation.identifier).pairs() == [
        ("user", "First question"),
        ("user", "Second question"),
    ]


def test_ce18_install_model_returns_path_and_checks_existing_weight_digest(tmp_path, monkeypatch):
    content = b"verified synthetic model bytes"
    digest = hashlib.sha256(content).hexdigest()
    monkeypatch.setattr(
        assistant,
        "spec_of",
        lambda name: dict(
            url="https://example.org/model.gguf",
            bytes=len(content),
            sha256=digest,
        ),
    )
    calls = []

    def fake_download(url, target, progress, *, expected_bytes, digest):
        calls.append(target)
        target.write_bytes(content)
        return target, digest

    monkeypatch.setattr(assistant, "download", fake_download)
    installed = assistant.install_model(tmp_path)
    assert installed == tmp_path / "model.gguf"
    assert assistant.install_model(tmp_path) == installed and len(calls) == 1
    installed.write_bytes(b"X" * len(content))
    assert assistant.install_model(tmp_path) == installed and len(calls) == 2
    assert installed.read_bytes() == content


def test_ce19_tle_tags_ignore_cell_note_rows(tmp_path):
    with closing(evidence(tmp_path, ["Name", "Value"], [("A", "1"), ("B", "2")])) as case:
        case.set_cell_note(1, 1, "Only-cell-note")
        case.bookmark(2, "Selected")
        case.set_cell_note(2, 0, "Another note")
        doc = AnalysisSnapshot(str(case.path), case.info, View(), b"")
        target = tmp_path / "session.tle_sess"
        TleSessionExport([doc], Settings(), case).run(target)
        assert json.loads(target.read_text())["SessionFiles"][case.info["path"]] == [2]


def test_ce19_tle_plugin_partial_tag_cannot_be_completed_by_cell_note(tmp_path):
    with closing(evidence(tmp_path, ["Name", "TLE_SourceLine"], [("A", "7"), ("B", "7")])) as case:
        case.info["format"] = "tle-plugin"
        case.bookmark(1, "Selected")
        case.set_cell_note(2, 0, "Not a bookmark")
        exporter = TleSessionExport([], Settings(), case)
        with pytest.raises(ValueError, match="partagent"):
            exporter.tags(case)


def test_ce20_multiple_group_summary_sorts_survive_two_tle_exports(tmp_path):
    headers = ["Parent", "Value"]
    columns = [{"column": i, "position": i, "width": 100} for i in range(len(headers))]
    sorts = [
        GroupSort(0, "summary", 0, True),
        GroupSort(0, "count", 0, False),
        GroupSort(0, "value", 0, True),
    ]
    view = View(groups=[0], summaries=[Summary(1, "sum")], group_sorts=sorts)
    for generation in range(2):
        target = tmp_path / f"view-{generation}.layout"
        write_tle_layout(target, headers, view, columns)
        view = read_tle_layout(target, headers).view
        assert view.group_sorts == sorts


@pytest.mark.parametrize("column", [-1, -2, -3])
def test_ce21_virtual_filter_never_becomes_unrelated_column(tmp_path, column):
    headers = ["Name", "Value", "Details"]
    columns = [{"column": i, "position": i, "width": 100} for i in range(len(headers))]
    target = tmp_path / "view.layout"
    target.write_bytes(b"previous layout")
    view = View(filters=[Filter(column, "eq", "2")])
    with pytest.raises(ValueError, match="virtuel|non exportable"):
        write_tle_layout(target, headers, view, columns)
    assert target.read_bytes() == b"previous layout"


@pytest.mark.parametrize("explicit", [False, True])
def test_ce11_ioc_split_clock_with_view_hint_or_explicit_pair(tmp_path, explicit):
    with closing(
        evidence(
            tmp_path,
            ["date", "time", "Message"],
            [
                ("2026-01-01", "12:34:56", "observed example.org"),
            ],
        )
    ) as case:
        doc = AnalysisSnapshot(str(case.path), case.info, View(timestamp_columns=[0]), b"")
        reader = WorkspaceReader([doc], active=case)
        columns = {doc.path: "date+time"} if explicit else {}
        with closing(
            hunt(reader, parse_indicators("example.org"), tmp_path / "hunts", time_columns=columns)
        ) as store:
            assert store.page()["rows"][0][8] == "2026-01-01 12:34:56"


def test_ce18_matching_size_does_not_reuse_incorrect_weights(tmp_path, monkeypatch):
    content = b"verified synthetic"
    digest = hashlib.sha256(content).hexdigest()
    target = tmp_path / "model.gguf"
    target.write_bytes(b"?" * len(content))
    monkeypatch.setattr(
        assistant,
        "spec_of",
        lambda _name: dict(
            url="https://example.org/model.gguf",
            bytes=len(content),
            sha256=digest,
        ),
    )

    def fake_download(_url, path, _progress, **_kwargs):
        path.write_bytes(content)
        return path, digest

    monkeypatch.setattr(assistant, "download", fake_download)
    assistant.install_model(tmp_path)
    assert target.read_bytes() == content
