"""The analysis grid gives labels the width and height available in their headers."""

import httpx
import pytest
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect


def header_geometry(page):
    return page.locator("#head th:has(.column-sort)").evaluate_all(
        """cells => Object.fromEntries(cells.map(cell => {
            const sort = cell.querySelector('.column-sort');
            const label = sort.querySelector('.column-name');
            const menu = cell.querySelector('.column-values');
            const grip = cell.querySelector('.grip');
            const rect = node => node.getBoundingClientRect();
            return [label.textContent, {
                width: rect(cell).width,
                name_width: label.clientWidth,
                text_width: label.scrollWidth,
                name_height: label.clientHeight,
                text_height: label.scrollHeight,
                horizontal_gap: rect(menu).left - rect(sort).right,
                vertical_gap: rect(menu).top - rect(sort).bottom,
                menu_clearance: rect(grip).left - rect(menu).right,
            }];
        }))"""
    )


@pytest.mark.parametrize("widths", [(116, 123, 107, 168, 89, 94, 168), (54,) * 7])
def test_grid_header_labels_use_the_available_space(server, widths):
    name = f"Grid labels at {widths[0]} pixels"
    labels = ["Artifact", "Source file", "Parser", "Event time", "Source", "Line", "Timestamp"]
    identifier = make_case(
        server,
        name,
        ",".join([*labels, "Details"])
        + "\n"
        + "Events,log.evtx,Evtx,2026-11-01T10:00:00Z,log.evtx,1,2026-11-01T10:00:00Z,Message\n"
        * 60,
    )
    endpoint = f"{server[0]}/api/cases/{identifier}/analyses/0/display"
    # Keep horizontal overflow even with compact columns, so the table doesn't stretch them.
    httpx.post(
        endpoint, json={"widths": dict(enumerate((*widths, 1200), start=1))}
    ).raise_for_status()

    with browser_page(server[0], name, width=1600, height=950) as page:
        page.wait_for_function("rowsRequest === null")
        for sorted_grid in [False, True]:
            if sorted_grid:
                sort = page.get_by_role("button", name="Sort by Timestamp", exact=True)
                sort.press("Shift+Enter")
                sorted_header = page.locator('#head th[aria-sort="ascending"]')
                expect(sorted_header.locator(".sort")).to_have_text("▲1")
            geometry = header_geometry(page)
            for label, width in zip(labels, widths):
                sizes = geometry[label]
                assert abs(sizes["width"] - width) <= 1, (label, sizes)
                assert sizes["text_width"] <= sizes["name_width"] + 1, (label, sizes)
                assert sizes["text_height"] <= sizes["name_height"] + 1, (label, sizes)
                assert -1 <= sizes["horizontal_gap"] <= 5 or -1 <= sizes["vertical_gap"] <= 5, (
                    label,
                    sizes,
                )
                assert sizes["menu_clearance"] >= -1, (label, sizes)

        grid = page.locator("#gridbody")
        grid.evaluate("node => { node.scrollTop = 320; }")
        assert grid.evaluate("node => node.scrollTop") > 300
        title_row = page.locator('#head th[data-column="7"]').bounding_box()
        filter_row = page.locator('#head th[data-filter-column="7"]').bounding_box()
        viewport = grid.bounding_box()
        assert abs(viewport["y"] - title_row["y"]) <= 1
        assert abs(title_row["y"] + title_row["height"] - filter_row["y"]) <= 1
        page.get_by_role("button", name="Values in Timestamp", exact=True).click()
        expect(page.locator("#column-values-title")).to_have_text("Values in Timestamp")
