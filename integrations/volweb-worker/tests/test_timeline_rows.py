"""Synthetic source rows through the worker and the native Timeliner grid."""

import csv
import json
from datetime import UTC, datetime

import pytest


def date(minute):
    return datetime(2026, 3, 20, 12, minute, tzinfo=UTC)


@pytest.fixture
def timeline_run(tmp_path, monkeypatch):
    from kogarasu_volweb_worker import __main__ as worker
    from volatility3.framework import automagic, plugins
    from volatility3.plugins.timeliner import Timeliner, TimeLinerInterface, TimeLinerType

    class Source(TimeLinerInterface):
        _required_framework_version = (2, 0, 0)

        @classmethod
        def get_requirements(cls):
            return []

    class ProcessSource(Source):
        def generate_timeline(self):
            yield "later process", TimeLinerType.CREATED, date(8)
            yield "earlier process", TimeLinerType.CREATED, date(0)
            yield "later process", TimeLinerType.CREATED, date(1)

    class FileSource(Source):
        def generate_timeline(self):
            yield "later file", TimeLinerType.CHANGED, date(5)
            if failure:
                raise failure
            yield "earlier file", TimeLinerType.ACCESSED, date(4)
            yield "earlier file", TimeLinerType.MODIFIED, date(2)

    ProcessSource.__module__ = "volatility3.plugins.linux.pslist"
    FileSource.__module__ = "volatility3.plugins.linux.lsof"
    sources = {
        "volatility3.plugins.linux.pslist.PsList": ProcessSource,
        "volatility3.plugins.linux.lsof.Lsof": FileSource,
    }

    def construct(context, _automagics, plugin, base, progress, _handler):
        from volatility3.framework.exceptions import UnsatisfiedException

        if plugin is Timeliner:
            return plugin(context, f"{base}.Timeliner", progress)
        if plugin is FileSource and isinstance(failure, UnsatisfiedException):
            raise failure
        return plugin()

    monkeypatch.setattr(plugins, "construct_plugin", construct)
    monkeypatch.setattr(automagic, "available", lambda _context: [])
    monkeypatch.setattr(worker, "resolve_analysis", lambda _os, key: sources[key])
    monkeypatch.setattr(worker.inventory, "runtime_plugin", lambda _key: Timeliner)
    source = tmp_path / "capture.raw"
    source.write_bytes(b"Synthetic timeline source")
    output = tmp_path / "output"
    output.mkdir()
    failure = None

    def run(source_failure=None):
        nonlocal failure
        failure = source_failure
        request = worker.Request(
            source, "linux", [(key, {}) for key in sources], (), "timeline", {}
        )
        worker.run_plugins(request, output, tmp_path, (0, 25, 64 * 1024))
        manifest = json.loads((output / "manifest.json").read_bytes())
        assert manifest["files"] == []
        assert not list(output.glob("volatility.body*"))
        return manifest["results"], output

    return run


def read_csv(output, result):
    with (output / result["file"]).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def test_timeline_emits_each_source_item_once_with_its_own_date_types(timeline_run):
    (primary, graph), output = timeline_run()
    assert primary["status"] == graph["status"] == "complete"
    columns = (
        "Plugin",
        "Description",
        "Created Date",
        "Modified Date",
        "Accessed Date",
        "Changed Date",
    )
    assert [tuple(row[key] for key in columns) for row in read_csv(output, primary)] == [
        ("ProcessSource", "earlier process", date(0).isoformat(), "", "", ""),
        ("ProcessSource", "later process", date(1).isoformat(), "", "", ""),
        ("FileSource", "earlier file", "", date(2).isoformat(), date(4).isoformat(), ""),
        ("FileSource", "later file", "", "", "", date(5).isoformat()),
    ]
    assert [(row["Created Date"], row["Count"]) for row in read_csv(output, graph)] == [
        (date(0).isoformat(), "1"),
        (date(1).isoformat(), "1"),
    ]


def test_failed_timeline_source_keeps_only_completed_sources(timeline_run):
    (primary, graph), output = timeline_run(ValueError("Incomplete source"))
    assert primary["status"] == graph["status"] == "partial"
    assert primary["error"] == graph["error"]
    assert "volatility3.plugins.linux.lsof.Lsof" in primary["error"]
    assert "Incomplete source" in primary["error"]
    rows = read_csv(output, primary)
    assert [row["Plugin"] for row in rows] == ["ProcessSource", "ProcessSource"]
    assert [row["Created Date"] for row in rows] == [date(0).isoformat(), date(1).isoformat()]


def test_timeline_lists_sources_skipped_during_construction(timeline_run):
    from volatility3.framework.exceptions import UnsatisfiedException

    (primary, graph), output = timeline_run(UnsatisfiedException({}))
    assert primary["status"] == graph["status"] == "partial"
    assert "volatility3.plugins.linux.lsof.Lsof" in primary["error"]
    assert "requirements" in primary["error"]
    assert len(read_csv(output, primary)) == 2


def test_timeline_timeout_does_not_publish_partial_csv_or_graph(timeline_run):
    (primary,), output = timeline_run(TimeoutError("Timed-out source"))
    assert primary["status"] == "timeout"
    assert not list(output.glob("*.csv"))
