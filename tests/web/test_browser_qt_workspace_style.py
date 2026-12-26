"""Approved compact Host design: real UI geometry, theme inheritance and reachability."""

from _audit import command
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect
from test_browser_process_lineage import PARENT, _case_csv, _open_lineage
from test_browser_report_studio import create_reviewed_draft, open_studio


def assert_list(items):
    """The first two visible entries share one column rather than tiles."""
    expect(items.nth(1)).to_be_visible()
    # Read both rectangles in one browser turn; an asynchronous list refresh may
    # replace its buttons between separate locator operations.
    first, second = items.evaluate_all(
        "nodes => nodes.slice(0, 2).map(node => node.getBoundingClientRect().toJSON())"
    )
    assert abs(first["x"] - second["x"]) < 2
    assert second["y"] >= first["y"] + first["height"] - 1


def assert_no_horizontal_overflow(locator):
    assert locator.evaluate("e => e.scrollWidth <= e.clientWidth + 1")


def test_narrow_tables_keep_case_metadata_timeline_and_column_settings_legible(page):
    page.set_viewport_size({"width": 390, "height": 844})
    clipped = []

    def check_headers(selector):
        labels = page.locator(selector).get_by_role("columnheader")
        expect(labels.first).to_be_visible()
        clipped.extend(
            labels.evaluate_all(
                "cells => cells.filter(c => c.scrollWidth > c.clientWidth + 1).map(c => c.innerText)"
            )
        )

    page.click("#tab-cases")
    check_headers("#cases-view")
    page.click("#tab-timeline")
    page.wait_for_selector("#timeline-rows tr[data-tl-row]")
    check_headers("#timeline-classic-grid")
    page.click("#tab-analyses")
    for action, dialog in [("summaries", "#summaries-modal"), ("sort-priority", "#sort-modal")]:
        command(page, action, menu="view")
        check_headers(dialog)
        page.keyboard.press("Escape")
    assert not clipped


def test_narrow_workspaces_keep_scrolled_headers_aligned_and_legible(page):
    page.set_viewport_size({"width": 390, "height": 844})
    problems = []
    for tab in [
        "tab-imports",
        "tab-disks",
        "tab-actions",
        "subtab-indicators",
        "subtab-entities",
        "subtab-tracking",
    ]:
        page.click("#" + tab)
        panel = page.locator("#" + page.locator("#" + tab).get_attribute("aria-controls"))
        labels = panel.locator(".gridbody thead:visible th")
        expect(labels.first).to_be_visible()
        problems.extend(
            labels.evaluate_all(
                """cells => {
                    const clipped = cells.filter(c => c.scrollWidth > c.clientWidth + 1)
                        .map(c => c.innerText);
                    const first = cells[0], wrapper = first.closest('.gridbody');
                    if (wrapper) {
                        wrapper.scrollLeft = wrapper.scrollWidth;
                        const table = first.closest('table');
                        if (Math.abs(first.getBoundingClientRect().left - table.getBoundingClientRect().left) > 1)
                            clipped.push(first.innerText + " no longer aligns with the first column");
                    }
                    return clipped;
                }"""
            )
        )
    assert not problems


def test_checklist_uses_compact_rows_and_remains_reachable_on_narrow_windows(server):
    name = "Compact artifact review"
    make_case(server, name, "Host,Record\nLAB,One\n")
    with browser_page(server[0], name, width=1600, height=960) as page:
        trigger = page.get_by_role("button", name="Investigation checklist", exact=False)
        expect(trigger).to_have_css("border-top-left-radius", "0px")
        assert trigger.evaluate(
            """button => getComputedStyle(button).height ===
                getComputedStyle(document.querySelector('.menubar [data-menu="case"]')).height"""
        )
        trigger.press("Enter")
        expect(trigger).to_have_attribute("aria-expanded", "true")
        panel = page.locator("#artifact-checklist")
        rows = panel.locator("#artifact-checks article")
        assert_list(rows)
        expect(rows.first).to_have_css("border-top-left-radius", "0px")
        buttons = panel.locator("#checklist-evidence-areas button")
        assert_list(buttons)
        panel.get_by_role("button", name="Prefetch", exact=True).click()
        review = page.locator("#artifact-review-modal")
        review.get_by_label("Evidence or notes").fill(
            "Review the source inventory and retain notes."
        )
        review.get_by_label("Flag for follow-up").check()
        review.get_by_role("button", name="Save review").click()
        flagged = rows.filter(has=page.get_by_role("button", name="Prefetch", exact=True))
        expect(flagged).to_contain_text("Review the source inventory")
        expect(flagged).to_contain_text("Follow-up")
        for width in (900, 600, 390):
            page.set_viewport_size({"width": width, "height": 844})
            assert_no_horizontal_overflow(panel)
            assert_no_horizontal_overflow(page.locator("#artifact-checks"))
        flagged.get_by_role("button", name="Prefetch", exact=True).click()
        expect(review.get_by_label("Evidence or notes")).to_have_value(
            "Review the source inventory and retain notes."
        )


def test_my_graphs_palette_is_a_list_without_changing_diagram_geometry(server):
    name = "Compact topology editor"
    make_case(server, name, "Host,Account\nWK-01,alex\n")
    with browser_page(server[0], name, width=1600, height=960) as page:
        command(page, "show-graph", menu="findings")
        page.get_by_label("Graph scope").select_option(label="My graphs")
        palette = page.get_by_role("region", name="Diagram components")
        assert_list(palette.locator(".diagram-stencil"))
        templates = palette.locator(".diagram-template")
        assert_list(templates)
        assert templates.first.bounding_box()["height"] >= 24
        page.get_by_role("button", name="Network topology template").click()
        canvas = page.get_by_role("region", name="Diagram canvas")
        gateway = canvas.get_by_role("button", name="Gateway", exact=True)
        expect(gateway).to_have_css("border-top-left-radius", "0px")
        point = gateway.evaluate("e => [e.style.left, e.style.top, e.style.width, e.style.height]")
        zoom = float(page.locator("#diagram-stage").evaluate("e => e.style.zoom"))
        box = gateway.bounding_box()
        assert abs(box["width"] - float(point[2][:-2]) * zoom) < 2
        assert abs(box["height"] - float(point[3][:-2]) * zoom) < 2
        gateway.focus()
        gateway.press("Shift+ArrowRight")
        assert gateway.evaluate("e => parseInt(e.style.left)") == int(point[0][:-2]) + 40
        page.get_by_role("button", name="Undo", exact=True).click()
        assert (
            gateway.evaluate("e => [e.style.left, e.style.top, e.style.width, e.style.height]")
            == point
        )
        page.set_viewport_size({"width": 390, "height": 844})
        expect(canvas).to_be_visible()
        expect(page.get_by_role("complementary", name="Graph editor")).to_be_visible()
        assert_no_horizontal_overflow(page.locator(".diagram-body"))


def test_report_editor_uses_theme_surfaces_and_keeps_document_preview(server):
    name = "Compact client report"
    make_case(server, name, "Host,Record\nLAB,One\n")
    with browser_page(server[0], name, width=1600, height=960) as page:
        command(page, "display-settings")
        page.locator("#settings-modal").get_by_label("Palette", exact=True).select_option("dark")
        page.keyboard.press("Escape")
        open_studio(page)
        heading = page.locator(".draft-studio-heading")
        assert heading.evaluate(
            """el => {
                const style = getComputedStyle(el);
                const probe = document.createElement('span');
                probe.style.backgroundColor = 'var(--alt)';
                probe.style.color = 'var(--text)';
                el.append(probe);
                const expected = getComputedStyle(probe);
                const matches = style.backgroundColor === expected.backgroundColor &&
                                style.color === expected.color;
                probe.remove();
                return matches;
            }"""
        )
        expect(page.locator(".report-drafts-dialog")).to_have_css("border-top-left-radius", "0px")
        create_reviewed_draft(page, "Compact handoff")
        assert_list(page.locator("#draft-review-metrics .draft-metric"))
        nav = page.locator(".draft-workflow")
        expect(nav).to_have_css("display", "flex")
        page.set_viewport_size({"width": 390, "height": 844})
        assert_no_horizontal_overflow(nav)
        page.get_by_role("button", name="4 Deliver", exact=True).click()
        expect(page.frame_locator("#draft-preview-frame").locator("body")).to_contain_text(
            "Compact handoff"
        )
        expect(page.get_by_role("button", name="Export ODT")).to_be_visible()


def test_graph_scopes_and_process_lineage_have_compact_panel_headers(server):
    name = "Compact evidence graph"
    make_case(server, name, _case_csv(PARENT))
    with browser_page(server[0], name, width=1600, height=960) as page:
        command(page, "show-graph", menu="findings")
        heading = page.locator("#graph-view .panel-title")
        expect(heading).to_have_css("display", "flex")
        page.select_option("#graph-scope", "correlations")
        expect(page.locator(".correlation-column").first).to_have_css(
            "border-top-left-radius", "0px"
        )
        page.click("#tab-analyses")
        dialog = _open_lineage(page)
        node = dialog.locator("#lineage-anchor .lineage-node")
        expect(node).to_be_visible(timeout=5000)
        expect(node).to_have_css("border-top-left-radius", "0px")
        expect(dialog.locator(".lineage-header h3")).to_have_css("font-size", "13px")
        page.set_viewport_size({"width": 390, "height": 844})
        expect(node).to_be_visible()


def test_host_feature_directory_lists_entries_without_overflow(server):
    name = "Compact help directory"
    make_case(server, name, "Host,Record\nLAB,One\n")
    with browser_page(server[0], name, width=1600, height=960) as page:
        command(page, "feature-directory")
        dialog = page.get_by_role("dialog", name="Feature directory")
        dialog.get_by_role("searchbox", name="Search features").fill("case")
        items = dialog.locator(".fd-group[open] .fd-card")
        assert_list(items)
        page.set_viewport_size({"width": 390, "height": 844})
        assert_no_horizontal_overflow(dialog)
        assert_no_horizontal_overflow(dialog.locator(".fd-content"))
        query = dialog.get_by_role("searchbox", name="Search features")
        query.fill("signet")
        expect(dialog.get_by_role("heading", name="Case bookmarks")).to_be_visible()
