from pathlib import Path

from fireblade.core import linux_logs
from tests.core.test_import_audit_archives import PASSWORD
from tests.core.test_import_audit_archives_external import require
from tests.core.test_import_audit_linux_logs import LINE, SECOND, read_rows


def test_verified_zip_member_and_native_sibling_fit_exact_read_budget(tmp_path, monkeypatch):
    require("7zip")
    source = Path(__file__).parents[1] / "fixtures/import-resilience-archives/aes-zstd.zip"
    member_bytes = 20 * len(LINE) + len(SECOND)
    # The reader counts ZIP spooling, decoded member bytes, and plain-log line reads.
    expected = source.stat().st_size + member_bytes + member_bytes
    monkeypatch.setattr(linux_logs, "MAX_EXPANDED", expected)

    report = linux_logs.parse(source, tmp_path, request_password=lambda label, retry: PASSWORD)

    assert report["expanded_bytes"] == expected
    assert not report["warnings"]
    assert [row["PID"] for row in read_rows(report)] == ["513"] * 20 + ["514"]
