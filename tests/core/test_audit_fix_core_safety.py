"""Defensive lifecycle preflight and durability tests; no evidence erasure is executed."""

from pathlib import Path

import pytest

from fireblade.core import case_destruction, destruction, report_actions
from fireblade.core.paths import ensure_export_destination


def test_ce24_refuses_removal_without_recorded_digest(tmp_path, monkeypatch):
    source = tmp_path / "synthetic.csv"
    source.write_text("Name\nreview\n")

    def never_remove(*args, **kwargs):
        pytest.fail("An initial fingerprint is required before any removal")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", never_remove)
        with pytest.raises(ValueError, match="empreinte"):
            report_actions.remove_source({"path": str(source), "status": "error"})
    assert source.read_text() == "Name\nreview\n"


def test_ce25_report_write_error_preserves_previous_complete_report(tmp_path):
    target = tmp_path / "collection-summary.csv"
    target.write_bytes(b"previous complete report")
    entries = [
        dict(path="first.csv", status="complete", tools=[]),
        dict(path="second.csv", status="error", tools=[]),
    ]

    def translate(value):
        if value == "error":
            raise OSError("simulated report formatter error")
        return value

    with pytest.raises(OSError, match="formatter"):
        report_actions.export_rows(entries, target, translate)
    assert target.read_bytes() == b"previous complete report"
    assert not list(tmp_path.glob("*.partial"))


def test_ce25_protects_work_files_outside_visible_rows(tmp_path, monkeypatch):
    target = tmp_path / "analysis.timeline"
    target.write_text("synthetic existing work")
    original_open = Path.open

    def only_safe_writes(path, mode="r", *args, **kwargs):
        if path == target and any(flag in mode for flag in "wa+"):
            pytest.fail("The report writer must not touch a protected path")
        return original_open(path, mode, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", only_safe_writes)
        with pytest.raises(ValueError):
            report_actions.export_rows(
                [dict(path="not-the-analysis.csv", status="complete", tools=[])],
                target,
                protected=[target],
            )
    assert target.read_text() == "synthetic existing work"


@pytest.mark.parametrize("registered_in", ["session", "collection"])
def test_ce25_protects_external_working_csv_registered_in_provenance(tmp_path, registered_in):
    from types import SimpleNamespace

    # The parser output need not live in the case's own workspace directories.
    working = tmp_path / "parser.csv"
    working.write_text("Name,Value\nreview,1\n")
    source = tmp_path / "source.db"
    doc = SimpleNamespace(
        path=str(tmp_path / "records.timeline"),
        source_info={"path": str(source), "working_path": str(working)},
    )
    if registered_in == "session":
        args = {"documents": [doc]}
    else:
        args = {"reports": [{"documents": [{"path": doc.path, "source": doc.source_info}]}]}
    with pytest.raises(ValueError):
        ensure_export_destination(working, **args)
    ensure_export_destination(tmp_path / "new-report.csv", **args)
    assert working.read_text() == "Name,Value\nreview,1\n"


@pytest.mark.parametrize(
    "relative",
    [
        "workspace.json",
        "case-extra/workspace.json",
        "case-extra/case-extra/evidence/upload/source.csv",
        "assistant/conversation.jsonl",
        "destruction/record.json",
        "collections/run/collection.json",
        "collections/run/results/records.csv",
        "package-provenance.json",
    ],
)
def test_ce25_case_state_and_ingested_files_are_not_export_destinations(tmp_path, relative):
    folder = tmp_path / "case"
    target = folder / relative
    target.parent.mkdir(parents=True)
    target.write_bytes(b"synthetic case state")
    with pytest.raises(ValueError):
        ensure_export_destination(target, case_folder=folder)
    safe = folder / "new-analyst-report.csv"
    ensure_export_destination(safe, case_folder=folder)
    assert target.read_bytes() == b"synthetic case state"


def fake_case(tmp_path):
    folder = tmp_path / "case"
    folder.mkdir()
    (folder / "case.json").write_text('{"name":"Synthetic case"}')
    return folder


def fake_outcome(entries, method, *, on_result=None, **_kwargs):
    """A normal lifecycle outcome supplied by a double; no file is touched."""
    items = []
    for entry in entries:
        item = dict(
            entry,
            state="deleted",
            deleted=True,
            verified=False,
            passes_done=0,
            sha256_after=None,
            started="2026-01-01T10:00:00Z",
            finished="2026-01-01T10:00:01Z",
            error=None,
        )
        if on_result:
            on_result(item)
        items.append(item)
    return dict(
        id="synthetic-operation",
        method=method,
        label="Quick erase (delete only)",
        passes=0,
        operator="",
        witness="",
        reason="",
        started="2026-01-01T10:00:00Z",
        finished="2026-01-01T10:00:01Z",
        status="complete",
        files=items,
        bytes=sum(entry["size"] for entry in entries),
        limitations="Synthetic result",
        attachments=[],
    )


def test_ce23_root_cleanup_failure_keeps_partial_certificate_and_journal(tmp_path, monkeypatch):
    folder = fake_case(tmp_path)
    certificate = tmp_path / "certificate.html"
    original_rmdir = Path.rmdir

    def unavailable(path):
        if path == folder:
            raise OSError("simulated retained case folder")
        return original_rmdir(path)

    monkeypatch.setattr(destruction, "destroy", fake_outcome)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "rmdir", unavailable)
        record = case_destruction.destroy_case(
            folder, destruction.QUICK, certificate_path=certificate
        )
    assert record["status"] == "partial" and not record["folder_removed"]
    assert str(folder) in record["remaining_folders"]
    assert certificate.is_file() and "Partiel" in certificate.read_text(encoding="utf-8")
    recovered, _images = case_destruction.read_journal(record["journal"])
    assert recovered["files"][0]["deleted"] is True
    assert recovered["folder_removed"] is False
    # The stub did not erase any fixture bytes.
    assert (folder / "case.json").exists()


def test_ce23_primary_renderer_failure_has_durable_result_for_recovery(tmp_path, monkeypatch):
    folder = fake_case(tmp_path)
    certificate = tmp_path / "certificate.html"
    original_write = case_destruction.write_certificate

    def broken(target, document, **kwargs):
        if target == certificate:
            raise OSError("simulated final render failure")
        return original_write(target, document, **kwargs)

    monkeypatch.setattr(destruction, "destroy", fake_outcome)
    monkeypatch.setattr(case_destruction, "write_certificate", broken)
    record = case_destruction.destroy_case(folder, destruction.QUICK, certificate_path=certificate)
    assert record["status"] == "partial"
    assert "render failure" in record["certificate_error"]
    assert not certificate.exists()
    recovered, _images = case_destruction.read_journal(record["journal"])
    assert [item["state"] for item in recovered["files"]] == ["deleted"]
    retry = tmp_path / "retry.html"
    case_destruction.certificate_from_journal(record["journal"], retry)
    assert retry.is_file() and "case.json" in retry.read_text(encoding="utf-8")
    assert (folder / "case.json").exists()


def test_ce23_failed_destination_preflight_never_reaches_irreversible_stage(tmp_path, monkeypatch):
    folder = fake_case(tmp_path)

    def never_destroy(*args, **kwargs):
        pytest.fail("The destination must be checked before any irreversible stage")

    monkeypatch.setattr(destruction, "destroy", never_destroy)
    with pytest.raises(OSError):
        case_destruction.destroy_case(
            folder, destruction.QUICK, certificate_path=tmp_path / "absent" / "certificate.html"
        )
    assert (folder / "case.json").read_text() == '{"name":"Synthetic case"}'


def test_ce23_cancelled_result_callback_runs_without_file_action(tmp_path):
    folder = fake_case(tmp_path)
    entry = destruction.plan([folder / "case.json"], folder, method=destruction.QUICK)
    observed = []
    result = destruction.destroy(
        entry, destruction.QUICK, cancel=lambda: True, on_result=observed.append
    )
    assert len(observed) == 1 and observed[0]["state"] == "cancelled"
    assert result["files"] == observed and result["status"] == "partial"
    assert (folder / "case.json").exists()


def test_dt12_failed_client_report_replace_does_not_unlink_prior_report(tmp_path, monkeypatch):
    import os

    from fireblade.core import client_report

    target = tmp_path / "report.html"
    target.write_bytes(b"Previously validated report")
    original_unlink = Path.unlink

    def denied_replace(*args, **kwargs):
        raise PermissionError("simulated destination file lock")

    def only_remove_temporary(path, *args, **kwargs):
        if path == target:
            pytest.fail("A failed replace must never unlink a previous report")
        return original_unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", denied_replace)
        patch.setattr(Path, "unlink", only_remove_temporary)
        with pytest.raises(PermissionError):
            client_report.write(target, {"html": "<html>new report</html>"})
    assert target.read_bytes() == b"Previously validated report"
    assert not list(tmp_path.glob("*.partial"))


def test_ce23_finalization_and_secondary_render_errors_do_not_hide_primary_receipt(
    tmp_path, monkeypatch
):
    folder = fake_case(tmp_path)
    certificate = tmp_path / "certificate.html"
    monkeypatch.setattr(destruction, "destroy", fake_outcome)

    def finalization(record):
        record.update(
            status="partial", volume_removed=False, volume_error="Volume retained for review"
        )

    def secondary(_record, _images):
        raise OSError("simulated Word failure")

    record = case_destruction.destroy_case(
        folder,
        destruction.QUICK,
        certificate_path=certificate,
        finalize_record=finalization,
        on_certificate=secondary,
    )
    assert record["status"] == "partial" and "Word failure" in record["certificate_word_error"]
    assert "Volume retained for review" in certificate.read_text(encoding="utf-8")
    recovered, _ = case_destruction.read_journal(record["journal"])
    assert (
        recovered["volume_removed"] is False
        and recovered["volume_error"] == "Volume retained for review"
    )
    assert recovered["certificate_word_error"] == record["certificate_word_error"]


def test_ce23_failed_primary_render_preserves_prior_certificate_and_skips_dependent_writer(
    tmp_path, monkeypatch
):
    folder = fake_case(tmp_path)
    certificate = tmp_path / "certificate.html"
    certificate.write_text("previous certificate")
    original_write = case_destruction.write_certificate
    monkeypatch.setattr(destruction, "destroy", fake_outcome)

    def broken(target, document, **kwargs):
        if target == certificate:
            raise OSError("simulated final render failure")
        return original_write(target, document, **kwargs)

    calls = []
    monkeypatch.setattr(case_destruction, "write_certificate", broken)
    record = case_destruction.destroy_case(
        folder,
        destruction.QUICK,
        certificate_path=certificate,
        on_certificate=lambda *_args: calls.append("dependent render"),
    )
    assert record["certificate_error"] and not record.get("certificate")
    assert certificate.read_text() == "previous certificate"
    assert not calls


def test_ce23_journal_write_refusal_stops_receipt_processing_and_preserves_known_prefix(
    tmp_path, monkeypatch
):
    folder = fake_case(tmp_path)
    (folder / "extra.txt").write_text("synthetic item")
    original_line = case_destruction._journal_line

    def broken(stream, value):
        if value.get("type") == "file":
            raise OSError("simulated journal storage failure")
        return original_line(stream, value)

    monkeypatch.setattr(case_destruction, "_journal_line", broken)
    monkeypatch.setattr(destruction, "destroy", fake_outcome)
    record = case_destruction.destroy_case(
        folder, destruction.QUICK, certificate_path=tmp_path / "certificate.html"
    )
    assert record["status"] == "partial" and "journal storage failure" in record["journal_error"]
    assert (folder / "case.json").exists() and (folder / "extra.txt").exists()
    recovered, _ = case_destruction.read_journal(record["journal"])
    assert recovered["status"] == "partial"
    assert sorted((item["relative"], item["state"]) for item in recovered["files"]) == [
        ("case.json", "unknown"),
        ("extra.txt", "unknown"),
    ]
