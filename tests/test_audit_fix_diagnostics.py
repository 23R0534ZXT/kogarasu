"""Qualification reporting checks without running any destructive probe."""

import json
import sys
from types import SimpleNamespace

import pytest

from scripts.audit import gallery


def test_gallery_dismisses_native_dialogs_and_records_failed_requests(tmp_path):
    listeners = {}
    page = SimpleNamespace(on=lambda event, callback: listeners.setdefault(event, callback))
    tour = gallery.Tour(page, tmp_path)
    calls = []
    dialog = SimpleNamespace(
        accept=lambda: calls.append("accept"), dismiss=lambda: calls.append("dismiss")
    )
    listeners["dialog"](dialog)
    assert calls == ["dismiss"]
    listeners["requestfailed"](
        SimpleNamespace(
            url="http://127.0.0.1/api/example", method="GET", failure="connection closed"
        )
    )
    assert tour.failed and "connection closed" in tour.failed[0]


def test_gallery_requires_disposable_case_opt_in(tmp_path, monkeypatch):
    # The real tour is deliberately never invoked here.
    monkeypatch.setattr(
        gallery, "run", lambda *_args, **_kwargs: pytest.fail("tour must not start")
    )
    with pytest.raises(SystemExit) as exit_info:
        gallery.main(
            ["--url", "http://127.0.0.1:8080", "--case", "example", "--out", str(tmp_path)]
        )
    assert exit_info.value.code == 2


def test_functional_report_does_not_pass_an_unexercised_optional_step(tmp_path, monkeypatch):
    from scripts.benchmarks import audit_functional

    monkeypatch.setattr(
        audit_functional,
        "source_protection",
        lambda *_: {
            "finding": False,
            "hayabusa_source_export": {"status": "not_exercised_without_source_archive"},
            "raw_collection_export": {"source_overwritten": False},
        },
    )
    output = tmp_path / "report"
    monkeypatch.setattr(
        sys, "argv", ["audit", "--directory", str(output), "--only", "source_protection"]
    )
    with pytest.raises(SystemExit) as exit_info:
        audit_functional.main()
    assert exit_info.value.code != 0
    report = json.loads((output / "results.json").read_text())
    assert report["checks"][0]["status"] == "partial"
