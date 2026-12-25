"""The import must finish whatever the memory: a file far larger than the budget.

The test uses the real DuckDB buffer setting and imports a file larger than that
budget. The separate retry tests exercise the adaptive capacity paths.
"""

import csv

import pytest

from fireblade.core.settings import Settings

ROWS = 120000
WIDE = 40


def write_big_log(path, rows=ROWS, columns=WIDE):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Timestamp"] + ["c%d" % index for index in range(columns - 1)])
        for row in range(rows):
            writer.writerow(
                ["2026-11-14 08:%02d:%02d" % (row // 3600 % 60, row // 60 % 60)]
                + ["valeur %d-%d" % (row, column) for column in range(columns - 1)]
            )


def test_a_file_larger_than_the_active_budget_is_still_imported(tmp_path, monkeypatch):
    root = tmp_path / "evidence"
    root.mkdir()
    source = root / "auth.log"
    write_big_log(source)
    size = source.stat().st_size
    settings = Settings(memory_mb=64, threads=1)
    from fireblade.core.engine import Case

    case = Case(tmp_path / "direct.timeline", settings=settings)
    try:

        def budget():
            value, unit = (
                case.db.execute("SELECT current_setting('memory_limit')").fetchone()[0].split()
            )
            assert unit == "MiB"
            return float(value)

        before = budget()
        assert before <= 64 and size > before * 1024**2
        scan = case._import_single_pass
        observed_budgets = []

        def verify_budget(*args, **kwargs):
            observed_budgets.append(budget())
            return scan(*args, **kwargs)

        monkeypatch.setattr(case, "_import_single_pass", verify_budget)
        case.import_csv(source)
        assert observed_budgets == [before]
        assert budget() == before
        assert case.info["rows"] == ROWS
        # Columns are named c0, c1... in file order, so c0 is the timestamp and c1 the first value.
        values = case.db.execute('SELECT "c1" FROM events WHERE __row_id = ?', [ROWS]).fetchone()
        assert values[0] == "valeur %d-0" % (ROWS - 1)
    finally:
        case.close()


def test_the_retry_grows_the_budget_until_there_is_no_room(tmp_path):
    from fireblade.core.settings import grown_memory

    budget = 64
    steps = []
    while True:
        bigger = grown_memory(budget, ceiling_mb=2048)
        if not bigger:
            break
        steps.append(bigger)
        budget = bigger
    assert steps[0] == max(64 * 4, 64 + 512) and steps[-1] == 2048
    assert steps == sorted(steps) and len(steps) < 10, "la progression doit être courte et monotone"


def test_a_file_past_the_threshold_is_committed_chunk_by_chunk(tmp_path, monkeypatch):
    """A 100 GB export cannot commit once: past the threshold, chunks are committed."""
    from fireblade.core.engine import Case

    source = tmp_path / "big.log"
    # Larger than the per-chunk budget, so the import is chunked, not created in one go.
    write_big_log(source, rows=60000, columns=12)
    monkeypatch.setattr(Case, "huge_threshold", lambda self: 1)
    case = Case(tmp_path / "direct.timeline", settings=Settings(memory_mb=64, threads=1))
    try:
        info = case.import_csv(source)
        assert info["rows"] == 60000
        # c0 is the timestamp column; the values start at c1.
        assert (
            case.db.execute('SELECT "c1" FROM events WHERE __row_id = 60000').fetchone()[0]
            == "valeur 59999-0"
        )
        assert (
            case.db.execute("SELECT count(*) FROM events WHERE __row_id IS NULL").fetchone()[0] == 0
        )
        assert case.streaming_chunks > 1, "le fichier est commité par tranches, pas d’un bloc"
    finally:
        case.close()


def test_a_file_within_the_threshold_is_read_in_one_pass(tmp_path):
    """A file that fits one transaction is read once, not through temporary chunks."""
    from fireblade.core.engine import Case

    source = tmp_path / "big.log"
    write_big_log(source, rows=60000, columns=12)
    case = Case(tmp_path / "direct.timeline", settings=Settings(memory_mb=64, threads=1))
    try:
        info = case.import_csv(source)
        assert info["rows"] == 60000
        assert case.single_pass_used, "sous le seuil, le fichier doit etre lu d'un seul passage"
        assert case.streaming_chunks == 0
        assert (
            case.db.execute('SELECT "c1" FROM events WHERE __row_id = 60000').fetchone()[0]
            == "valeur 59999-0"
        )
        assert (
            case.db.execute("SELECT count(*) FROM events WHERE __row_id IS NULL").fetchone()[0] == 0
        )
        assert not list(tmp_path.glob(".fireblade-import-*"))
    finally:
        case.close()


def test_a_cancel_during_the_single_pass_ends_cancelled_and_leaves_no_table(tmp_path):
    """An interrupt inside the one-pass read must surface as a cancellation."""
    import threading

    from fireblade.core.engine import Case
    from fireblade.core.errors import OperationCancelled

    source = tmp_path / "big.log"
    write_big_log(source, rows=300000, columns=20)
    case = Case(tmp_path / "direct.timeline", settings=Settings(memory_mb=256, threads=1))
    timer = threading.Timer(0.2, case.interrupt)
    try:
        timer.start()
        with pytest.raises(OperationCancelled):
            case.import_csv(source)
        assert case.db.execute("SHOW TABLES").fetchall() == []
    finally:
        timer.cancel()
        case.close()


def test_the_threshold_scales_with_the_budget_and_never_bites_small_files():
    from fireblade.core.engine import Case

    small = Case.__new__(Case)
    small.settings = Settings(memory_mb=64)
    large = Case.__new__(Case)
    large.settings = Settings(memory_mb=4096)
    assert small.huge_threshold() >= 2 * 1024**3, "jamais de bascule pour un fichier ordinaire"
    assert large.huge_threshold() > small.huge_threshold()
