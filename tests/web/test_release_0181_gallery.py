"""The visual audit must reach workspaces after conditionally hidden tabs."""

import pytest
from _host_requirements import requires_posix_host_store
from conftest import make_case

from scripts.audit.gallery import run

pytest.importorskip("playwright.sync_api")


@requires_posix_host_store
@pytest.mark.parametrize("tabs_only", [True, False])
def test_visual_audit_reaches_timeline_and_tracking_without_search_history(
    server, tmp_path, tabs_only
):
    name = f"Novel gallery traversal {tabs_only}"
    make_case(server, name, "Date,Message\n2026-03-29T01:00:00Z,Checked\n")
    tour = run(
        server[0],
        name,
        tmp_path / "shots",
        1500,
        900,
        tabs_only,
        disposable_case=True,
    )
    assert not tour.aborted, tour.page_errors
    assert not tour.page_errors
    # This synthetic Host has no Hayabusa pack. Its explicit rules-unavailable
    # response is a capability limit, not a failure of the tour's traversal.
    expected_refusal = f"400 GET {server[0]}/api/rules"
    assert not [request for request in tour.failed if request != expected_refusal]
    assert not [
        item
        for item in tour.findings
        if item["kind"] == "button without a name" and "memory-" in item["what"]
    ]
    assert list((tmp_path / "shots").glob("*-tab-timeline.png"))
    assert list((tmp_path / "shots").glob("*-tab-actions-tracking.png"))
