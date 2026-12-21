"""Import CatScale data and inspect its actual timeline through Chromium."""

import csv
import io
import tarfile

from _audit import pick_import_source


def test_catscale_import_timeline_uses_event_clocks_and_exports_exact_dates(empty_page, tmp_path):
    source = tmp_path / "catscale_hashes-node-20240209-1000.tar.gz"
    header = (
        "Inode,Hard link Count,Full Path,Last Access,Last Modification,Last Status Change,"
        "File Creation,User,Group,File Permissions,File Size(bytes)\n"
    )
    stat = (
        "1,1,/tmp/reference,2024-02-08 10:10:11.987654321 +0100,"
        "2024-02-07 10:10:11.123456789 +0100,-,-,demo,demo,-rw-r--r--,12\n"
    )
    with tarfile.open(source, "w:gz") as archive:
        for name, data in (
            ("catscale_out/Misc/hashes-node-20240209-1000-full-timeline.csv", header + stat),
            ("catscale_out/User_Files/home/demo/.zsh_history", ": 1707297011:0;/usr/bin/date -u\n"),
        ):
            payload = data.encode()
            member = tarfile.TarInfo(name)
            member.size = len(payload)
            archive.addfile(member, io.BytesIO(payload))

    page = empty_page
    pick_import_source(page, "import-file")
    page.set_input_files("#preview-input", str(source))
    page.wait_for_selector("#preview-body .preview-card")
    assert "CatScale" in page.inner_text("#preview-body")
    page.select_option("#import-layout", "artifacts")
    page.click("#preview-import")
    page.wait_for_selector("#body tr[data-row]", timeout=60000)
    page.wait_for_function("!document.querySelector('#import-progress-modal.show')")
    page.click("#tab-timeline")
    page.click("#timeline-build")
    page.wait_for_function(
        "!timelineState.loading && timelineState.payload?.count === 2", timeout=60000
    )
    page.wait_for_selector("#timeline-rows tr[data-tl-row]")
    assert "2024-02-07" in page.inner_text("#timeline-rows")
    assert "2024-02-09" not in page.inner_text("#timeline-rows")

    with page.expect_download() as downloaded:
        page.click("#timeline-export")
    with downloaded.value.path().open(encoding="utf-8-sig", newline="") as incoming:
        rows = list(csv.DictReader(incoming))
    assert len(rows) == 2
    assert {row["Source_date_field"] for row in rows} == {"Dernière modification", "Horodatage UTC"}
    assert {row["Date_UTC"] for row in rows} == {
        "2024-02-07 09:10:11 UTC",
        "2024-02-07 09:10:11.123456789 UTC",
    }
    assert {row["Source_date"] for row in rows} == {
        "2024-02-07T09:10:11+00:00",
        "2024-02-07 10:10:11.123456789 +0100",
    }
