"""Case checklist evidence opens the matching source record and preserves manual reviews."""

from urllib.parse import parse_qs, urlsplit

from _browser import browser_page, serving
from conftest import make_case
from playwright.sync_api import expect

from fireblade.web.feature_catalog import catalogue
from fireblade.web.service import Library


def _checklist(page):
    page.click("#checklist-toggle")
    checklist = page.locator("#artifact-checklist")
    return checklist


def test_open_tagged_finding_and_candidate_from_the_pinned_checklist(tmp_path):
    root, evidence = tmp_path / "cases", tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "processes.csv").write_text(
        "EventID,Channel,Image,CommandLine,EventRecordID\n"
        "3,Microsoft-Windows-Sysmon/Operational,other.exe,other,200\n"
        "1,Microsoft-Windows-Sysmon/Operational,example.exe,example /test,201\n"
    )
    (evidence / "alerts.csv").write_text(
        "RuleTitle,Level,MitreTactics,RuleID,EventID,RecordID,Computer\n"
        "Local test service,high,Persis ¦ Exec,11111111-2222-4333-8444-555555555555,7045,51,LAB\n"
    )
    name = "Checklist source records"
    library = Library(root)
    try:
        identifier = library.create_case(name, "", "windows")["id"]
        library.import_source(identifier, evidence, organization="files")
    finally:
        library.close()
    with serving(root) as base, browser_page(base, name) as page:
        checklist = _checklist(page)
        checklist.get_by_role("button", name="Prefetch", exact=True).click()
        review = page.locator("#artifact-review-modal")
        review.get_by_label("Review status").select_option("reviewed")
        review.get_by_label("Evidence or notes").fill("Independent manual review")
        review.get_by_role("button", name="Save review").click()
        expect(page.locator("#artifact-check-count")).to_contain_text("1 of")
        initial = page.locator("#artifact-check-count").inner_text()
        execution = checklist.get_by_role("button", name="Execution", exact=True)
        execution.press("Enter", timeout=3500)
        dialog = page.get_by_role("dialog", name="Execution evidence", exact=True)
        candidates = dialog.get_by_role("region", name="Candidate artifact records")
        candidate = candidates.get_by_role("article").filter(has_text="processes.csv").first
        expect(candidate).to_contain_text("line 2")
        candidate.get_by_role("button", name="Open source row").click()
        selected = page.locator("#body tr.sel")
        expect(selected).to_contain_text("example /test")
        expect(selected).to_have_attribute("data-row", "2")
        page.click("#checklist-toggle")
        expect(page.locator("#artifact-check-count")).to_have_text(initial)
        checklist.get_by_role("button", name="Persistence", exact=True).click()
        detail = page.get_by_role("dialog", name="Persistence evidence", exact=True)
        finding = (
            detail.get_by_role("region", name="Tactic-tagged findings")
            .get_by_role("article")
            .filter(has_text="Local test service")
        )
        expect(finding).to_contain_text("alerts.csv")
        finding.get_by_role("button", name="Open finding").click()
        expect(selected).to_contain_text("Local test service")
        expect(selected).to_have_attribute("data-row", "1")
        page.click("#checklist-toggle")
        expect(page.locator("#artifact-check-count")).to_have_text(initial)
        checklist.get_by_role("button", name="Impact", exact=True).click()
        impact = page.get_by_role("dialog", name="Impact evidence", exact=True)
        expect(impact.get_by_role("region", name="Tactic-tagged findings")).to_contain_text(
            "No tactic-tagged findings"
        )
        expect(impact.get_by_role("region", name="Candidate artifact records")).to_contain_text(
            "No candidate artifact records"
        )
        page.keyboard.press("Escape")
        expect(checklist.get_by_role("button", name="Impact", exact=True)).to_be_focused()

        # Another session closes the tab after the result was listed.
        checklist.get_by_role("button", name="Persistence", exact=True).click()
        expect(finding).to_be_visible()
        case_api = f"{base}/api/cases/{identifier}"
        analysis = next(
            item
            for item in page.request.get(case_api).json()["analyses"]
            if item["label"] == "alerts.csv"
        )
        assert page.request.delete(f"{case_api}/analyses/{analysis['index']}").ok
        finding.get_by_role("button", name="Open finding").click()
        source = page.locator("#source-row-modal")
        expect(source).to_contain_text("Local test service")
        expect(source.get_by_role("heading")).to_have_text("alerts.csv — line 1")
        with page.expect_request("**/closed/*/reopen") as reopened:
            source.get_by_role("button", name="Reopen source in Analyses").click(timeout=3500)
        assert reopened.value.post_data_json == {"recorded_path": analysis["recorded_path"]}
        expect(source).to_be_hidden()
        expect(selected).to_contain_text("Local test service")
        expect(selected).to_have_attribute("data-row", "1")
        expect(page.locator("#casecombo-label")).to_have_text(name)
        page.click("#checklist-toggle")
        expect(page.locator("#artifact-check-count")).to_have_text(initial)
        checklist.get_by_role("button", name="Prefetch", exact=True).click()
        expect(review.get_by_label("Review status")).to_have_value("reviewed")
        expect(review.get_by_label("Evidence or notes")).to_have_value("Independent manual review")


def test_area_pagination_empty_pages_and_stale_responses_on_small_screens(server):
    name = "Checklist pagination"
    identifier = make_case(server, name, "Item\nFirst\nSecond\n")
    base = server[0]
    endpoint = f"{base}/api/cases/{identifier}/checklist-evidence"
    areas = [
        {"id": key, "label": key.title(), "description": "Review actual case records."}
        for key in ("execution", "persistence", "impact")
    ]
    title = '<img src=x onerror="window.falseFinding=true">'

    with browser_page(base, name, width=390, height=800) as page:
        page.route(endpoint, lambda route: route.fulfill(json={"areas": areas}))
        held, cursors = [], []

        def page_results(route):
            query = parse_qs(urlsplit(route.request.url).query)
            key = query["area"][0]
            area = next(a for a in areas if a["id"] == key)
            result = {
                "area": area,
                "findings": [],
                "candidates": [],
                "notes": [],
                "next_cursor": None,
            }
            if key == "persistence":
                held.append((route, result))
                return
            if key == "execution":
                cursor = query.get("cursor", [None])[0]
                cursors.append(cursor)
                if cursor is None:
                    result.update(
                        next_cursor="p:2/next", notes=["Only readable sources are included."]
                    )
                elif cursor == "p:2/next":
                    result["next_cursor"] = "page 3"
                elif cursor == "page 3":
                    result["candidates"] = [
                        {
                            "title": title,
                            "reason": "Recorded process creation",
                            "source": "events.csv",
                            "record": "grid.duckdb",
                            "line": 2,
                            "analysis": 0,
                            "row_id": 2,
                            "proof": "opaque",
                        }
                    ]
                    result["next_cursor"] = "last"
            route.fulfill(json=result)

        page.route(endpoint + "?**", page_results)
        checklist = _checklist(page)
        checklist.get_by_role("button", name="Execution", exact=True).click(timeout=3500)
        dialog = page.get_by_role("dialog", name="Execution evidence", exact=True)
        expect(dialog).to_contain_text("Only readable sources are included.")
        expect(dialog.get_by_role("article")).to_contain_text(title)
        expect(dialog.get_by_role("status")).to_contain_text("0 findings · 1 candidate record")
        assert cursors == [None, "p:2/next", "page 3"]
        dialog.get_by_role("button", name="Load more results").press("Enter")
        expect(dialog.get_by_role("button", name="Load more results")).to_be_hidden()
        assert cursors[-1] == "last"
        assert not page.evaluate("window.falseFinding")
        assert dialog.evaluate("node => node.scrollWidth <= node.clientWidth + 1")
        expect(dialog.get_by_role("button", name="Load more results")).to_be_hidden()
        with page.expect_request(endpoint + "?area=persistence"):
            dialog.get_by_label("Investigation area", exact=True).select_option("persistence")
        page.get_by_label("Investigation area", exact=True).select_option("impact")
        impact = page.get_by_role("dialog", name="Impact evidence", exact=True)
        expect(impact).to_contain_text("No candidate artifact records")
        route, result = held.pop()
        result["notes"] = ["Stale result from another area"]
        result["next_cursor"] = "stale next page"
        route.fulfill(json=result)
        page.evaluate(
            "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
        )
        assert not held
        expect(impact).not_to_contain_text("Stale result from another area")
        page.keyboard.press("Escape")
        expect(checklist.get_by_role("button", name="Execution", exact=True)).to_be_focused()


def test_source_request_cannot_open_another_case_after_dismissal(server):
    first, second = "Checklist waiting on a source", "Checklist switched case"
    identifier = make_case(server, first, "Value\nFirst case row\n")
    make_case(server, second, "Value\nSecond case row\n")
    endpoint = f"{server[0]}/api/cases/{identifier}/checklist-evidence"
    area = {"id": "execution", "label": "Execution", "description": "Review process records."}
    record = {"record": "private source", "line": 1, "proof": "private proof"}
    with browser_page(server[0], first) as page:
        page.route(endpoint, lambda route: route.fulfill(json={"areas": [area]}))
        page.route(
            endpoint + "?**",
            lambda route: route.fulfill(
                json={
                    "area": area,
                    "candidates": [
                        {
                            **record,
                            "title": "First case row",
                            "source": "events.csv",
                            "reason": "Process creation",
                            "analysis": 0,
                            "row_id": 1,
                        }
                    ],
                    "findings": [],
                    "notes": [],
                    "next_cursor": None,
                }
            ),
        )
        held = []
        page.route(endpoint + "/source", lambda route: held.append(route))
        page.get_by_role("button", name="Help", exact=True).click()
        quick = page.get_by_role("searchbox", name="Search all features")
        quick.fill("persistance")
        quick.press("Enter")
        directory = page.get_by_role("dialog", name="Feature directory")
        directory.get_by_role("button", name="Open evidence by investigation area").click(
            timeout=3500
        )
        checklist = page.locator("#artifact-checklist")
        checklist.get_by_role("button", name="Execution", exact=True).press("Enter")
        dialog = page.get_by_role("dialog", name="Execution evidence")
        with page.expect_request(endpoint + "/source") as sent:
            dialog.get_by_role("button", name="Open source row").click()
        assert sent.value.method == "POST"
        assert not urlsplit(sent.value.url).query
        assert sent.value.post_data_json == record
        page.keyboard.press("Escape")
        page.click("#tab-cases")
        page.get_by_role("row").filter(has_text=second).dblclick()
        expect(page.locator("#casecombo-label")).to_have_text(second)
        expect(page.locator("#body tr[data-row]")).to_contain_text("Second case row")
        held.pop().fulfill(
            json={
                "reference": {"record": record["record"], "line": 1},
                "recorded_path": "private source",
                "analysis": None,
                "closed_index": 0,
                "row_id": 1,
                "label": "First case",
                "columns": ["Value"],
                "values": ["First case row"],
            }
        )
        page.evaluate(
            "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
        )
        expect(page.locator("#source-row-modal")).to_be_hidden()
        expect(page.locator("#body tr.sel")).to_have_count(0)
        expect(page.locator("#casecombo-label")).to_have_text(second)


def test_changed_analysis_identity_cannot_select_a_different_grid_record(server):
    name = "Checklist replaced grid index"
    identifier = make_case(server, name, "Item\nDecoy unit one\nDecoy unit two\n")
    root = f"{server[0]}/api/cases/{identifier}"
    endpoint = root + "/checklist-evidence"
    area = {"id": "execution", "label": "Execution", "description": "Review process creation."}
    record = {"record": "relative.timeline", "line": 2, "proof": "opaque"}
    with browser_page(server[0], name) as page:
        analysis = page.request.get(root).json()["analyses"][0]
        page.route(endpoint, lambda route: route.fulfill(json={"areas": [area]}))
        page.route(
            endpoint + "?**",
            lambda route: route.fulfill(
                json={
                    "area": area,
                    "candidates": [
                        {
                            **record,
                            "title": "Original evidence",
                            "source": "events.csv",
                            "reason": "Process creation",
                            "analysis": 99,
                            "row_id": 80,
                        }
                    ],
                    "findings": [],
                    "notes": [],
                    "next_cursor": None,
                }
            ),
        )
        attempts = []

        def resolve(route):
            attempts.append(route.request.post_data_json)
            if len(attempts) == 1:
                route.fulfill(
                    status=409, json={"detail": "The original source changed. Refresh results."}
                )
            elif len(attempts) == 4:
                route.fulfill(
                    status=409, json={"detail": "Source file replaced during grid lookup."}
                )
            else:
                route.fulfill(
                    json={
                        "reference": {"record": record["record"], "line": 2},
                        "analysis": 0,
                        "row_id": 2,
                        "recorded_path": analysis["recorded_path"],
                    }
                )

        page.route(endpoint + "/source", resolve)

        def replaced_result(route):
            response = route.fetch()
            result = response.json()
            result["recorded_path"] = (
                "replacement analysis, same index"
                if len(attempts) == 2
                else analysis["recorded_path"]
            )
            route.fulfill(json=result)

        page.route(root + "/analyses/0/rows?**source_row=2**", replaced_result)
        _checklist(page).get_by_role("button", name="Execution", exact=True).click()
        page.get_by_role("button", name="Open source row").click()
        expect(
            page.get_by_text("The original source changed. Refresh results.", exact=True)
        ).to_be_visible()
        expect(page.locator("#body tr.sel")).to_have_count(0)
        page.get_by_role("button", name="Refresh results").click()
        page.get_by_role("button", name="Open source row").click()
        assert attempts == [record, record]
        expect(
            page.get_by_text("The source grid changed. Refresh the investigation area.", exact=True)
        ).to_be_visible()
        expect(page.locator("#body tr.sel")).to_have_count(0)
        page.get_by_role("button", name="Open source row").click()
        expect(
            page.get_by_text("Source file replaced during grid lookup.", exact=True)
        ).to_be_visible()
        assert attempts == [record] * 4
        expect(page.locator("#body tr.sel")).to_have_count(0)


def test_feature_directory_lists_case_evidence_by_investigation_area():
    entry = next(
        item for item in catalogue()["features"] if item["name"] == "Evidence by investigation area"
    )
    assert entry["action"] == "checklist-evidence"
    assert {"persistence", "execution", "impact", "persistance"} <= {
        word.casefold() for word in entry["aliases"]
    }


def test_family_navigation_tagged_records_and_chronology_columns(tmp_path):
    import httpx
    from test_case_family_reviews import family_case

    root, identifier = family_case(tmp_path, "combined")
    with serving(root) as base, browser_page(base, "Synthetic family review") as page:
        checklist = _checklist(page)
        families = checklist.get_by_role("region", name="Case artifact families")
        family = families.locator("article").filter(has_text="Prefetch").first
        expect(family).to_be_visible(timeout=3500)
        family.get_by_role("button", name="Prefetch", exact=True).click()
        review = page.locator("#artifact-review-modal")
        review.get_by_label("Review status").select_option("in_progress")
        review.get_by_label("Evidence or notes").fill("Reconcile the run count")
        review.get_by_role("button", name="Save review").click()
        family.get_by_role("button", name="Open linked action").click(timeout=3500)
        expect(page.locator("#ae-title")).to_have_value("Review Prefetch")
        expect(page.locator("#ae-detail")).to_have_value("Reconcile the run count")
        page.locator('#action-modal [data-act="settings-close"]').click()
        page.click("#checklist-toggle")
        family.get_by_role("button", name="Go to prefetch.csv").click()
        expect(page.locator("#body tr.sel")).to_contain_text("prefetch record")
        row = int(page.locator("#body tr.sel").get_attribute("data-row"))
        url = f"{base}/api/cases/{identifier}/tracking/events"
        httpx.post(
            url,
            json={
                "analysis": 0,
                "row": row,
                "tags": ["Lab tag"],
                "level": "high",
                "description": "Review this run",
                "comment": "Examiner comment",
                "machine": "LAB",
            },
        ).raise_for_status()
        page.click("#checklist-toggle")
        family.get_by_role("button", name="1 tagged item", exact=True).click(button="right")
        expect(family.get_by_role("link", name="prefetch.csv · row 1 · Lab tag")).to_be_visible()
        page.click("#checklist-toggle")
        page.click("#tab-actions")
        page.click("#subtab-tracking")
        log = page.locator("#sub-tracking table")
        expect(log.locator("th")).to_have_text(
            [
                "Date/Time",
                "Interest level",
                "Description",
                "Information source",
                "Impacted machine",
                "Comments",
            ]
        )
        entry = log.locator("tbody tr").filter(has_text="Review this run")
        expect(entry.locator("td").nth(4)).to_have_text("LAB")
        expect(entry.locator("td").nth(5)).to_have_text("Examiner comment")
        expect(entry.get_by_text("Lab tag", exact=True)).to_be_visible()
        page.locator("#sub-tracking").get_by_role("button", name="Group…").click()
        page.get_by_label("Impacted machine", exact=True).check()
        page.click("#table-group-apply")
        log.get_by_role("button", name="▸ Impacted machine · LAB (1)").click()
        entry.get_by_role("button", name="Review this run").click()
        expect(page.locator("#track-tags")).to_have_value("Lab tag")


def test_saved_custom_family_remains_editable_while_its_only_source_is_unavailable(tmp_path):
    import httpx
    from test_case_family_reviews import family_case

    root, identifier = family_case(tmp_path, "files", ("prefetch", "proxy"))
    with serving(root) as base, httpx.Client(base_url=f"{base}/api/cases/{identifier}/") as client:
        family = next(
            f for f in client.get("checklist").json()["families"] if f["id"].startswith("family-")
        )
        key = family["id"]
        check = (
            client.patch(
                f"checklist/{key}", json={"status": "in_progress", "note": "Original review."}
            )
            .raise_for_status()
            .json()
        )
        source = family["sources"][0]
        record = root / identifier / source["record"]
        parked = record.rename(tmp_path / "offline-source")
        unavailable = {f["id"]: f for f in client.get("checklist").json()["families"]}
        assert key in unavailable
        assert unavailable[key]["sources"] == [] and unavailable[key]["tagged_count"] is None
        with browser_page(base, "Synthetic family review", wait_rows=False) as page:
            region = _checklist(page).get_by_role("region", name="Case artifact families")
            card = region.locator("article").filter(has_text=family["label"])
            expect(card).to_contain_text("Source unavailable")
            expect(card).to_contain_text("Original review.")
            expect(card.get_by_role("button", name="Open linked action")).to_be_visible()
            expect(card.get_by_role("button", name="Go to", exact=False)).to_have_count(0)
            expect(card.get_by_role("button", name="tagged item", exact=False)).to_have_count(0)
            card.get_by_role("button", name=family["label"], exact=True).click()
            review = page.locator("#artifact-review-modal")
            expect(review.get_by_label("Review status")).to_have_value("in_progress")
            review.get_by_label("Evidence or notes").fill("Updated while offline.")
            review.get_by_role("button", name="Save review").click()
            expect(card).to_contain_text("Updated while offline.")
        parked.rename(record)
        restored = next(f for f in client.get("checklist").json()["families"] if f["id"] == key)
        assert restored["source_records"] == [source["record"]]
        assert restored["action_id"] == check["action_id"] and restored["tagged_count"] == 0
        assert restored["note"] == "Updated while offline."
