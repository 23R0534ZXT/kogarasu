"""Column review uses the active evidence scope and keeps layout choices separate."""

import re

import httpx
from _audit import command, import_more
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect


def test_medium_family_mounts_visible_columns_and_scrolls_to_last_field(server):
    headers = [f"Field {n}" for n in range(50)]
    values = [f"Value {n}" for n in range(50)]
    name = "Medium family viewport"
    make_case(server, name, ",".join(headers) + "\n" + ",".join(values) + "\n")
    with browser_page(server[0], name, width=1000) as page:
        cells = page.locator("#body tr[data-row='1'] [data-cell]")
        expect(cells.filter(has_text="Value 0")).to_have_count(1)
        assert cells.count() < len(headers)
        page.locator("#gridbody").evaluate("el => el.scrollLeft = el.scrollWidth")
        expect(page.get_by_role("button", name="Sort by Field 49", exact=True)).to_be_visible()
        expect(cells.filter(has_text="Value 49")).to_be_visible()
        page.locator("#gridbody").evaluate("el => el.scrollLeft = 0")
        expect(cells.filter(has_text="Value 0")).to_be_visible()


def test_branch_visibility_and_case_default_survive_reopening(server):
    name = "Column visibility across views"
    identifier = make_case(server, name, "Kind,Early,Late,Missing\na,yes,,\nb,,yes,\n")
    endpoint = f"{server[0]}/api/cases/{identifier}"
    with browser_page(server[0], name) as page:
        page.get_by_role("button", name="Sort by Kind").click(button="right")
        page.locator('#row-menu [data-act="group-by-column"]').click()
        page.get_by_role("button", name="Focus a", exact=True).click()
        page.locator(".grid-preferences").click()
        page.get_by_role("button", name="Hide empty columns in this group", exact=True).click()
        page.locator("#columns-modal").get_by_role("button", name="Close", exact=True).click()
        expect(page.get_by_role("button", name="Sort by Late")).to_have_count(0)
        page.click("#group-clear")
        expect(page.get_by_role("button", name="Sort by Missing")).to_be_visible(timeout=2500)
        page.locator(".grid-preferences").click()
        with page.expect_response(lambda r: r.url == endpoint and r.request.method == "PATCH"):
            page.get_by_label("Hide empty columns across this case").check()
        expect(page.locator("#columns-list [data-col='4']")).not_to_be_checked()
        page.locator("#columns-modal").get_by_role("button", name="Close", exact=True).click()
        import_more(page, server, "later.csv", "Other,Missing\nkept,\n")
        page.locator("#tree [data-analysis]").filter(has_text="later.csv").click()
        expect(page.get_by_role("button", name="Sort by Other")).to_be_visible()
        expect(page.get_by_role("button", name="Sort by Missing")).to_have_count(0)
    assert httpx.get(endpoint).json()["hide_empty_columns"] is True
    with browser_page(server[0], name) as page:
        page.locator("#tree [data-analysis]").filter(has_text="events.csv").click()
        expect(page.get_by_role("button", name="Sort by Missing")).to_have_count(0)
        expect(page.get_by_role("button", name="Sort by Late")).to_be_visible()


def test_column_statistics_match_filtered_records_and_exclude_blank_distinct_values(server):
    name = "Column statistics in the filtered grid"
    identifier = make_case(server, name, "Kind,Value\na,x\na,x\na,   \nb,z\n")
    endpoint = f"{server[0]}/api/cases/{identifier}/analyses/0/column-stats"
    result = httpx.post(endpoint, json={"column": 1, "context": {"groups": [0], "path": ["a"]}})
    assert result.status_code == 200, result.text
    assert result.json() == {"rows": 3, "filled": 2, "distinct": 1}
    with browser_page(server[0], name) as page:
        page.get_by_role("textbox", name="Filter Value", exact=True).fill("=x")
        expect(page.locator("#body tr[data-row]")).to_have_count(2)
        header = page.get_by_role("button", name="Sort by Value", exact=True)
        header.hover()
        tip = page.get_by_role("tooltip")
        expect(tip).to_be_hidden(timeout=150)
        expect(tip).to_contain_text("2 rows · 2 filled · 0 empty · 1 distinct", timeout=3500)
        page.get_by_role("textbox", name="Filter Value", exact=True).hover()
        expect(tip).to_be_hidden()


def test_header_fit_quick_move_and_palette_pin_use_the_chosen_field(server):
    name = "Review header commands"
    make_case(server, name, "Kind,URL,Long field\na,https://example.test/," + "long " * 70 + "\n")
    with browser_page(server[0], name) as page:
        fields = page.locator("#head th[data-column]")
        last = fields.last
        before = last.bounding_box()["width"]
        last.locator(".grip").click(button="right")
        fit = page.get_by_role("button", name="Fit column to contents")
        expect(fit).to_be_visible(timeout=1500)
        fit.click()
        assert last.bounding_box()["width"] > before + 50
        last.click(button="right")
        page.get_by_role("button", name="Move next to row number").click()
        expect(fields.nth(1)).to_contain_text("Long field")
        expect(fields.nth(1)).not_to_have_class(re.compile("pinned"))
        page.locator("#body tr[data-row]").first.locator("[data-cell='1']").click()
        page.keyboard.press("Control+k")
        page.fill("#palette-input", "pin right")
        page.get_by_role("option", name="Pin right", exact=False).click()
        expect(page.locator("#head th[data-column].pinned-right")).to_contain_text("URL")
        page.keyboard.press("Control+k")
        page.fill("#palette-input", "pin right")
        page.get_by_role("option", name="Pin right", exact=False).click()
        expect(page.locator("#head th[data-column].pinned-right")).to_contain_text(
            "URL", timeout=1500
        )
        page.keyboard.press("Control+k")
        page.fill("#palette-input", "pin left")
        page.get_by_role("option", name="Pin left", exact=False).click()
        expect(page.locator("#head th[data-column].pinned-left")).to_contain_text("URL")


def test_drag_in_preferences_updates_visual_order(server):
    name = "Arrange columns visually"
    make_case(server, name, "First,Second,Third\n1,2,3\n")
    with browser_page(server[0], name) as page:
        page.locator(".grid-preferences").click()
        rows = page.locator("#columns-list [draggable=true]")
        expect(rows).to_have_count(3, timeout=1500)
        rows.nth(2).drag_to(rows.nth(0), target_position={"x": 8, "y": 2})
        expect(rows.first).to_contain_text("Third")
        page.locator("#columns-modal").get_by_role("button", name="Close", exact=True).click()
        expect(page.locator("#head th[data-column]").nth(1)).to_contain_text("Third")


def test_key_values_identify_source_fields_without_mislabeling_event_providers(server):
    name = "Field context across evidence families"
    make_case(
        server,
        name,
        "Provider,EventID,URL,KeyPath,Text,ExecutableName,EntryNumber,AppId\n"
        "Microsoft-Windows-Security-Auditing,4625,https://example.test/,HKLM\\Software,4625,app.exe,172,Example.App\n"
        "Other,4625,,,4625,,,\n",
    )
    with browser_page(server[0], name) as page:
        rows = page.locator("#body tr[data-row]")
        event = rows.first.locator("[data-cell='1'] .artifact-value")
        expect(event).to_have_text("4625", timeout=1500)
        expect(event).to_have_attribute("title", "Windows Security · Failed logon")
        expect(rows.nth(1).locator("[data-cell='1'] .artifact-value")).to_have_attribute(
            "title", "Event identifier"
        )
        for field in [2, 3, 5, 6, 7]:
            expect(rows.first.locator(f"[data-cell='{field}'] .artifact-value")).to_be_visible()
        expect(rows.first.locator("[data-cell='4'] .artifact-value")).to_have_count(0)


def test_compact_header_and_double_click_fit_at_right_grip(server):
    name = "Compact labels and last grip"
    identifier = make_case(
        server,
        name,
        "URL,OriginalSourceAccountIdentifier,"
        + ",".join(f"Field{i}" for i in range(15))
        + ",Last\n"
        + "https://example.test/,"
        + "x," * 16
        + "word " * 60
        + "\n",
    )
    endpoint = f"{server[0]}/api/cases/{identifier}/analyses/0/display"
    assert httpx.post(endpoint, json={"widths": {"1": 47}}).is_success
    with browser_page(server[0], name) as page:
        label = page.locator("#head th[data-column='1'] .column-name")
        assert label.evaluate("n => n.scrollWidth <= n.clientWidth")
        long_label = page.get_by_role(
            "button", name="Sort by OriginalSourceAccountIdentifier"
        ).locator(".column-name")
        assert long_label.evaluate("n => n.scrollWidth <= n.clientWidth")
        grip = page.locator("#head th[data-column]").last.locator(".grip")
        grip.scroll_into_view_if_needed()
        last = page.locator("#head th[data-column]").last
        before = last.bounding_box()["width"]
        grip.dblclick()
        expect(last).to_have_css("width", re.compile(r"[5-9]\d\d|1\d\d\d"))
        assert last.bounding_box()["width"] > before + 50


def test_branch_visibility_follows_nested_drill_until_leaving_its_parent(server):
    name = "Nested column visibility"
    make_case(server, name, "Kind,Type,Value\na,x,\nb,x,second\n")
    with browser_page(server[0], name) as page:
        page.click("#grid-tools")
        page.locator('#grid-menu [data-act="group-column"]').click()
        for level in [0, 1]:
            page.locator(f"#group-levels [data-group-level='{level}']").check()
        page.click('[data-act="group-apply"]')
        page.get_by_role("button", name="Focus a", exact=True).click()
        page.locator(".grid-preferences").click()
        page.get_by_role("button", name="Hide empty columns in this group", exact=True).click()
        page.locator("#columns-modal").get_by_role("button", name="Close", exact=True).click()
        page.get_by_role("button", name="Focus x", exact=True).click()
        expect(page.get_by_role("button", name="Sort by Type")).to_be_visible()
        expect(page.get_by_role("button", name="Sort by Value")).to_have_count(0, timeout=1500)
        page.click("#group-clear")
        expect(page.get_by_role("button", name="Sort by Value")).to_be_visible()


def test_failed_empty_scan_can_be_retried_from_the_same_column_command(server):
    name = "Retry an unavailable column scan"
    identifier = make_case(server, name, "Data,Blank\nvisible,\n")
    with browser_page(server[0], name) as page:
        page.route(
            f"{server[0]}/api/cases/{identifier}/analyses/0/empty-columns",
            lambda route: route.fulfill(status=503, json={"detail": "Scan unavailable"}),
            times=1,
        )
        command(page, "hide-grid-empty-columns")
        expect(page.locator("#status")).to_contain_text("Scan unavailable")
        command(page, "hide-grid-empty-columns")
        expect(page.get_by_role("button", name="Sort by Blank")).to_have_count(0, timeout=1500)


def test_case_empty_column_action_applies_even_after_grid_exceptions(server):
    name = "Automatic column visibility scopes"
    identifier = make_case(server, name, "Data,Blank,Private\nvisible,,manual\n")
    endpoint = f"{server[0]}/api/cases/{identifier}"
    with browser_page(server[0], name) as page:
        import_more(page, server, "second.csv", "Blank,Other\n,shown\n")
        # A layout saved in 0.16.7-r5 has no case preference revision.
        httpx.post(
            f"{endpoint}/analyses/1/display",
            json={"hide_empty_override": False, "shown_empty": [1]},
        ).raise_for_status()
        page.locator("#tree [data-analysis]").filter(has_text="events.csv").click()
        page.get_by_role("button", name="Sort by Private", exact=True).click(button="right")
        with page.expect_response(
            lambda response: response.url == f"{endpoint}/analyses/0/display"
            and response.request.method == "POST"
        ) as saved:
            page.get_by_role("button", name="Hide column in this grid", exact=True).click()
        assert saved.value.json()["hidden"] == [3]
        command(page, "hide-case-empty-columns")
        blank = page.get_by_role("button", name="Sort by Blank", exact=True)
        expect(blank).to_have_count(0)
        command(page, "show-grid-empty-columns")
        expect(blank).to_be_visible()
        assert httpx.get(endpoint).json()["hide_empty_columns"] is True
        command(page, "hide-case-empty-columns")
        expect(blank).to_have_count(0)
        page.locator("#tree [data-analysis]").filter(has_text="second.csv").click()
        expect(page.get_by_role("button", name="Sort by Other", exact=True)).to_be_visible()
        expect(blank).to_have_count(0)

    with browser_page(server[0], name) as page:
        page.locator("#tree [data-analysis]").filter(has_text="events.csv").click()
        expect(page.get_by_role("button", name="Sort by Data", exact=True)).to_be_visible()
        blank = page.get_by_role("button", name="Sort by Blank", exact=True)
        expect(blank).to_have_count(0)
        command(page, "show-case-empty-columns")
        expect(blank).to_be_visible()
        expect(page.get_by_role("button", name="Sort by Private", exact=True)).to_have_count(0)
        page.locator("#tree [data-analysis]").filter(has_text="second.csv").click()
        expect(page.get_by_role("button", name="Sort by Other", exact=True)).to_be_visible()
        expect(blank).to_be_visible()
        assert httpx.get(endpoint).json()["hide_empty_columns"] is False
        page.get_by_role("button", name="Sort by Other", exact=True).click(button="right")
        page.get_by_role("button", name="Group by this column", exact=True).click()
        page.get_by_role("button", name="Focus shown", exact=True).click()
        command(page, "hide-grid-empty-columns")
        expect(blank).to_have_count(0)
        page.click("#group-clear")
        expect(page.get_by_role("button", name="Sort by Other", exact=True)).to_be_visible()
        expect(blank).to_have_count(0)
        page.locator("#tree [data-analysis]").filter(has_text="events.csv").click()
        expect(page.get_by_role("button", name="Sort by Data", exact=True)).to_be_visible()
        expect(blank).to_be_visible()
        command(page, "show-case-empty-columns")
        page.locator("#tree [data-analysis]").filter(has_text="second.csv").click()
        expect(page.get_by_role("button", name="Sort by Other", exact=True)).to_be_visible()
        expect(blank).to_be_visible()


def test_hidden_columns_can_apply_to_one_grid_or_the_whole_case(server):
    name = "Column hiding scopes"
    identifier = make_case(server, name, "Language,ApplicationName,SHA1\n1033,Example,abc\n")
    endpoint = f"{server[0]}/api/cases/{identifier}"
    make_case(server, "Separate visibility case", "SHA1,ApplicationName\ndef,Other\n")
    with browser_page(server[0], name) as page:
        import_more(page, server, "second.csv", "SHA1,ApplicationName,Language\ndef,Other,1036\n")
        page.locator("#tree [data-analysis]").filter(has_text="events.csv").click()
        expect(page.locator("#body tr[data-row]")).to_contain_text(["1033"])
        for field, scope in [("SHA1", "this grid"), ("ApplicationName", "this case")]:
            page.get_by_role("button", name=f"Sort by {field}", exact=True).click(button="right")
            suffix = "/display" if scope == "this grid" else "/column-visibility"
            with page.expect_response(
                lambda response, suffix=suffix: response.url.endswith(suffix)
                and response.request.method in {"POST", "PATCH"}
            ) as saved:
                page.get_by_role("button", name=f"Hide column in {scope}", exact=True).click(
                    timeout=1500
                )
            assert saved.value.ok
            expect(page.get_by_role("button", name=f"Sort by {field}", exact=True)).to_have_count(0)
        page.locator("#tree [data-analysis]").filter(has_text="second.csv").click()
        expect(page.locator("#body tr[data-row]")).to_contain_text(["1036"])
        expect(page.get_by_role("button", name="Sort by SHA1", exact=True)).to_be_visible()
        expect(
            page.get_by_role("button", name="Sort by ApplicationName", exact=True)
        ).to_have_count(0)

    with browser_page(server[0], "Separate visibility case") as page:
        expect(
            page.get_by_role("button", name="Sort by ApplicationName", exact=True)
        ).to_be_visible()

    with browser_page(server[0], name) as page:
        page.locator("#tree [data-analysis]").filter(has_text="second.csv").click()
        expect(page.locator("#body tr[data-row]")).to_contain_text(["1036"])
        page.get_by_role("button", name="Hidden columns (1)", exact=True).click()
        restore = page.get_by_role("checkbox", name="Show ApplicationName", exact=True)
        expect(restore).not_to_be_checked()
        with page.expect_response(
            lambda response: response.url == endpoint + "/column-visibility"
            and response.request.method == "PATCH"
        ) as restored:
            # Restoring removes this control from the hidden-only list, so check's
            # same-element postcondition can race that intentional removal.
            restore.click()
        assert restored.value.ok
        assert restored.value.json()["hidden_columns"] == []
        expect(restore).to_have_count(0)
        assert httpx.get(endpoint).raise_for_status().json()["hidden_columns"] == []
        page.locator("#columns-modal").get_by_role("button", name="Close", exact=True).click()
        expect(
            page.get_by_role("button", name="Sort by ApplicationName", exact=True)
        ).to_be_visible()
        page.locator("#tree [data-analysis]").filter(has_text="events.csv").click()
        expect(page.locator("#body tr[data-row]")).to_contain_text(["1033"])
        expect(
            page.get_by_role("button", name="Sort by ApplicationName", exact=True)
        ).to_be_visible()
        expect(page.get_by_role("button", name="Sort by SHA1", exact=True)).to_have_count(0)


def test_empty_column_visibility_follows_expanded_groups_and_restores_ungrouped_columns(server):
    name = "Amcache expanded groups"
    make_case(
        server,
        name,
        "Language,ApplicationName,SHA1,IsOsComponent,FullPath\n"
        "65535,,abc,0,\n"
        "1033,Example,,false,C:\\Program Files\\Example\n",
    )
    with browser_page(server[0], name) as page:
        command(page, "hide-grid-empty-columns")
        page.get_by_role("button", name="Sort by Language", exact=True).click(button="right")
        page.get_by_role("button", name="Group by this column", exact=True).click()
        page.get_by_role("button", name="Expand 65535", exact=True).click()
        expect(page.get_by_role("button", name="Sort by SHA1", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Sort by IsOsComponent", exact=True)).to_be_visible()
        expect(
            page.get_by_role("button", name="Sort by ApplicationName", exact=True)
        ).to_have_count(0)
        expect(page.get_by_role("button", name="Sort by FullPath", exact=True)).to_have_count(0)

        page.get_by_role("button", name="Expand 1033", exact=True).click()
        expect(
            page.get_by_role("button", name="Sort by ApplicationName", exact=True)
        ).to_be_visible()
        expect(page.get_by_role("button", name="Sort by SHA1", exact=True)).to_be_visible()
        page.get_by_role("button", name="Collapse 65535", exact=True).click()
        expect(page.get_by_role("button", name="Sort by SHA1", exact=True)).to_have_count(0)
        page.click("#group-clear")
        expect(page.get_by_role("button", name="Sort by SHA1", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Sort by FullPath", exact=True)).to_be_visible()
