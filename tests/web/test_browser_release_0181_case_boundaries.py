"""Independent cross-case review with identical schemas and source basenames."""

import csv
import hashlib
from io import StringIO
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from _audit import command
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect

A_MESSAGE = "A evidence: " + "literal words preserved " * 12
B_MESSAGE = 'B evidence, "quoted"\nsecond original line'


def _csv(rows):
    output = StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["RawID", "Owner", "Message", "Secret"])
    writer.writerows(rows)
    return output.getvalue()


@pytest.fixture()
def pair(server):
    suffix = uuid4().hex[:8]
    content_a = _csv(
        [("00001", "Alice", A_MESSAGE, "A-only"), ("00002", "Bob", "A excluded", "A-other")]
    )
    content_b = _csv(
        [
            ("9007199254740993", "Bob", B_MESSAGE, "B-only"),
            ("9007199254740994", "Alice", "B excluded", "B-other"),
        ]
    )
    a = {
        "name": "Boundary A " + suffix,
        "owner": "Alice",
        "message": A_MESSAGE,
        "cell_note": "A cell annotation, independent of B",
        "row_note": "A row note, independent of B",
        "hidden": "Secret",
        "pinned": "RawID",
        "side": "left",
        "wrap": 2,
        "headers": ["RawID", "Owner", "Message"],
        "values": ["00001", "Alice", A_MESSAGE],
        "content": content_a,
    }
    b = {
        "name": "Boundary B " + suffix,
        "owner": "Bob",
        "message": B_MESSAGE,
        "cell_note": "B cell annotation, independent of A",
        "row_note": "B row note, independent of A",
        "hidden": "RawID",
        "pinned": "Secret",
        "side": "right",
        "wrap": 1,
        "headers": ["Owner", "Message", "Secret"],
        "values": ["Bob", B_MESSAGE, "B-only"],
        "content": content_b,
    }
    for spec in (a, b):
        spec["id"] = make_case(server, spec["name"], spec["content"])
    return a, b


def _open(page, spec):
    page.get_by_role("tab", name="Cases", exact=True).click()
    page.get_by_role("cell", name=spec["name"], exact=True).dblclick()
    expect(page.locator("#casecombo-label")).to_have_text(spec["name"])
    page.wait_for_function(
        "id => state.openCase?.id === id && rowsRequest === null && state.columnContext === gridSourceKey()",
        arg=spec["id"],
    )
    expect(page.locator("#body tr[data-row]").first).to_be_visible()


def test_delayed_client_details_cannot_fill_or_save_into_another_case(server, pair):
    a, b = pair
    endpoints = {spec["id"]: f"/api/cases/{spec['id']}/client" for spec in (a, b)}
    with httpx.Client(base_url=server[0]) as client:
        for spec in (a, b):
            client.put(
                endpoints[spec["id"]], json={"client": {"name": spec["name"]}}
            ).raise_for_status()
        previous = client.get(endpoints[a["id"]]).raise_for_status().json()
        with browser_page(server[0], a["name"]) as page:
            pending = []

            def delay(route):
                if route.request.method == "GET":
                    pending.append(route)
                else:
                    route.continue_()

            page.route(f"**{endpoints[a['id']]}", delay)
            page.locator("#tab-actions").click()
            with page.expect_request(lambda request: request.url.endswith(endpoints[a["id"]])):
                page.locator("#client-open").click()
            assert len(pending) == 1
            _open(page, b)
            with page.expect_response(lambda response: response.url.endswith(endpoints[a["id"]])):
                pending[0].fulfill(status=200, json=previous)
            page.wait_for_load_state("networkidle")
            expect(page.locator("#client-modal")).to_be_hidden()

            page.locator("#tab-actions").click()
            page.locator("#client-open").click()
            expect(page.locator("#cm-name")).to_have_value(b["name"])
            page.locator("#cm-name").fill("Updated second case client")
            with page.expect_response(lambda response: response.request.method == "PUT") as saved:
                page.locator("#client-save").click()
            assert saved.value.url.endswith(endpoints[b["id"]]) and saved.value.ok
        assert client.get(endpoints[a["id"]]).json()["client"]["name"] == a["name"]
        assert (
            client.get(endpoints[b["id"]]).json()["client"]["name"] == "Updated second case client"
        )


def _context(page, column, action):
    page.locator(f"#body tr[data-row='1'] [data-cell='{column}']").click(button="right")
    page.locator(f'#row-menu [data-act="{action}"]').click()


def _configure(page, spec, tmp_path):
    _context(page, 2, "cell-note")
    page.locator("#ask-input").fill(spec["cell_note"])
    page.locator('[data-act="ask-ok"]').click()
    expect(page.locator("#body tr[data-row='1'] [data-cell='2']")).to_have_attribute(
        "title", spec["cell_note"]
    )
    row = page.locator("#body tr[data-row='1']")
    row.get_by_role("button", name="Edit row note", exact=True).click()
    page.get_by_role("textbox", name="Bookmark note", exact=True).fill(spec["row_note"])
    page.get_by_role("button", name="Save note", exact=True).click()
    expect(row.get_by_role("button", name="Edit row note", exact=True)).to_have_text(
        spec["row_note"]
    )
    _context(page, spec["wrap"], "wrap-column")
    _context(
        page,
        0 if spec["side"] == "left" else 3,
        "pin-column" if spec["side"] == "left" else "pin-column-right",
    )
    _context(page, 3 if spec["side"] == "left" else 0, "hide-column")
    page.get_by_role("textbox", name="Filter Owner", exact=True).fill(spec["owner"])
    expect(page.locator("#body tr[data-row]")).to_have_count(1)

    # Persist the live view through the user-facing native-session round trip.
    # This distinguishes a durable view from a query being reset on navigation.
    with page.expect_download() as downloaded:
        command(page, "session-save")
    session = tmp_path / (spec["id"] + ".fireblade-session")
    downloaded.value.save_as(str(session))
    with page.expect_file_chooser() as chooser:
        command(page, "session-open")
    chooser.value.set_files(str(session))
    expect(page.locator("#status")).to_contain_text("Session opened: 1 analysis(es)")
    _assert_grid(page, spec)


def _assert_grid(page, spec, *, original_wrap=True):
    expect(page.locator("#casecombo-label")).to_have_text(spec["name"])
    expect(page.locator("#body tr[data-row]")).to_have_count(1)
    row = page.locator("#body tr[data-row='1']")
    expect(row.locator("[data-cell='1']")).to_have_text(spec["owner"])
    assert row.locator("[data-cell='2']").text_content() == spec["message"]
    expect(row.locator("[data-cell='2']")).to_have_attribute("title", spec["cell_note"])
    expect(row.get_by_role("button", name="Edit row note", exact=True)).to_have_text(
        spec["row_note"]
    )
    expect(page.get_by_role("textbox", name="Filter Owner", exact=True)).to_have_value(
        spec["owner"]
    )
    expect(page.get_by_role("button", name="Sort by " + spec["hidden"], exact=True)).to_have_count(
        0
    )
    expect(page.locator(f"#head th.pinned-{spec['side']} .column-sort")).to_have_text(
        spec["pinned"]
    )
    for column in (1, 2):
        wrapped = original_wrap and spec["wrap"] == column
        expect(row.locator(f"[data-cell='{column}']")).to_have_css(
            "white-space", "pre-wrap" if wrapped else "nowrap"
        )


def _assert_stored_notes(base, spec):
    endpoint = f"{base}/api/cases/{spec['id']}/analyses/0"
    notes = httpx.post(endpoint + "/cellnotes", json={"row_ids": [1, 2]}).raise_for_status().json()
    assert notes["notes"] == {"1": {"2": spec["cell_note"]}}
    bookmarks = httpx.get(endpoint + "/bookmarks").raise_for_status().json()
    assert bookmarks["bookmarks"] == [{"row_id": 1, "note": spec["row_note"]}]


def _copy_and_export(page, spec, tmp_path, *, headers=True):
    expected_rows = [spec["headers"], spec["values"]] if headers else [spec["values"]]
    expected = StringIO(newline="")
    csv.writer(expected, delimiter="\t", lineterminator="\n").writerows(expected_rows)
    # Clipboard transport may use native newlines; exports retain source text.
    expected_clipboard = page.evaluate(
        """async text => {
          await navigator.clipboard.writeText(text);
          const native = await navigator.clipboard.readText();
          await navigator.clipboard.writeText("");
          return native;
        }""",
        expected.getvalue().removesuffix("\n"),
    )
    page.locator("#body tr[data-row='1'] [data-row-select]").click()
    command(page, "copy-row")
    expect(page.locator("#status")).to_contain_text("1 row(s) copied as a table")
    assert page.evaluate("navigator.clipboard.readText()") == expected_clipboard
    with page.expect_download() as downloaded:
        command(page, "export-csv")
    exported = tmp_path / (spec["id"] + ".csv")
    downloaded.value.save_as(str(exported))
    with exported.open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.reader(stream)) == [spec["headers"], spec["values"]]


def test_divergent_case_reviews_survive_preferences_switches_reload_and_visible_exports(
    server, pair, tmp_path
):
    a, b = pair
    with browser_page(server[0], a["name"], height=1000) as page:
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        _configure(page, a, tmp_path)
        _open(page, b)
        _configure(page, b, tmp_path)
        command(page, "display-settings")
        display = page.get_by_role("dialog", name="Display settings", exact=True)
        display.get_by_label("Palette", exact=True).select_option("dark")
        display.get_by_role("button", name="Close", exact=True).click()
        command(page, "preferences")
        preferences = page.get_by_role("dialog", name="Preferences", exact=True)
        preferences.locator("#prefs-copy-headers").uncheck()
        preferences.get_by_role("button", name="Close", exact=True).click()

        for spec in (a, b, a):
            _open(page, spec)
            _assert_grid(page, spec)
            _copy_and_export(page, spec, tmp_path, headers=False)
        command(page, "preferences")
        preferences.locator("#prefs-copy-headers").check()
        preferences.get_by_role("button", name="Close", exact=True).click()
        page.reload()
        _open(page, b)
        _assert_grid(page, b)
        _copy_and_export(page, b, tmp_path)
        _open(page, a)
        _assert_grid(page, a)
        _copy_and_export(page, a, tmp_path)
        command(page, "display-settings")
        expect(display.get_by_label("Palette", exact=True)).to_have_value("dark")
        display.get_by_role("button", name="Close", exact=True).click()
        command(page, "preferences")
        expect(preferences.locator("#prefs-copy-headers")).to_be_checked()
        preferences.get_by_role("button", name="Close", exact=True).click()
        assert not page.failed, page.failed
    for spec in (a, b):
        _assert_stored_notes(server[0], spec)


def test_selected_case_portable_copy_does_not_inherit_the_open_cases_review(server, pair, tmp_path):
    a, b = pair
    with browser_page(server[0], a["name"], height=1000) as page:
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        _configure(page, a, tmp_path)
        _open(page, b)
        _configure(page, b, tmp_path)
        page.get_by_role("tab", name="Cases", exact=True).click()
        page.get_by_role("row").filter(
            has=page.get_by_role("cell", name=a["name"], exact=True)
        ).click()
        with page.expect_download(timeout=60000) as downloaded:
            page.locator('#cases-view [data-act="export-portable"]').click()
        package = tmp_path / "selected-a.fireblade"
        downloaded.value.save_as(str(package))
        assert page.evaluate("state.openCase.id") == b["id"]
        with page.expect_response(server[0] + "/api/cases/import-package") as imported:
            page.set_input_files("#package-input", str(package))
        assert imported.value.ok, imported.value.text()
        result = imported.value.json()
        copy = {**a, "id": result["id"], "name": result["name"]}
        expect(page.locator("#cases-body")).to_contain_text(copy["name"])
        assert page.evaluate("state.openCase.id") == b["id"]
        _open(page, copy)
        # Wrapping is a browser preference scoped to the original case identity.
        _assert_grid(page, copy, original_wrap=False)
        _copy_and_export(page, copy, tmp_path)
        _assert_stored_notes(server[0], copy)
        analysis = httpx.get(f"{server[0]}/api/cases/{copy['id']}").json()["analyses"][0]
        expected = a["content"].encode("utf-8")
        assert analysis["source_info"]["sha256"] == hashlib.sha256(expected).hexdigest()
        assert Path(analysis["source_info"]["path"]).read_bytes() == expected
        _open(page, b)
        _assert_grid(page, b)
        _copy_and_export(page, b, tmp_path)
        _open(page, a)
        _assert_grid(page, a)
        assert not page.failed, page.failed
    for spec in (a, b):
        _assert_stored_notes(server[0], spec)
