"""Custom diagram icons remain reusable and portable across graph drafts."""

import io
import re

import pytest
from _audit import command
from _browser import browser_page
from conftest import make_case
from PIL import Image
from playwright.sync_api import expect

SAFE_ICON = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect x="3" y="4" width="26" height="24" rx="4" fill="#13a5a0"/><circle cx="16" cy="16" r="7" fill="#fff"/></svg>'


def open_graph(page):
    command(page, "show-graph", menu="findings")
    page.get_by_label("Graph scope").select_option(label="My graphs")
    return page.get_by_role("region", name="Diagram components")


def import_icon(palette, name, content, filename="custom.svg", mime="image/svg+xml"):
    palette.locator("#diagram-component-import > summary").click()
    palette.get_by_label("Component name").fill(name)
    palette.get_by_label("Component image").set_input_files(
        {"name": filename, "mimeType": mime, "buffer": content}
    )
    palette.get_by_role("button", name="Save component", exact=True).click()


def test_custom_component_is_reusable_after_saving_and_reopening(server):
    title = "Custom symbols"
    case = make_case(server, title, "Host,Account\nWK-01,alex\n")
    with browser_page(server[0], title, width=1600, height=1000) as page:
        palette = open_graph(page)
        import_icon(palette, "Lab appliance", SAFE_ICON)
        custom = palette.get_by_role("button", name="Lab appliance", exact=True)
        expect(custom).to_be_visible()
        custom.click()
        canvas = page.get_by_role("region", name="Diagram canvas")
        node = canvas.get_by_role("button", name="Lab appliance", exact=True)
        expect(node).to_have_attribute("data-kind", "custom")
        expect(node.locator("img")).to_have_attribute("src", re.compile("^data:image/png;base64,"))
        page.get_by_label("Graph name").fill("Reusable icons")
        page.get_by_role("button", name="Save graph").click()
        expect(page.get_by_text("Saved in this case")).to_be_visible()
        payload = page.request.get(f"{server[0]}/api/cases/{case}/graph/components").json()
        assert payload["components"][0]["name"] == "Lab appliance"
        with page.expect_download() as download:
            page.get_by_role("button", name="Export SVG").click()
        assert b"data:image/png;base64," in download.value.path().read_bytes()
        with page.expect_download() as download:
            page.get_by_role("button", name="Export PNG").click()

        with Image.open(download.value.path()) as exported:
            assert any(
                pixel[:3] == (19, 165, 160)
                for pixel in exported.convert("RGBA").get_flattened_data()
            )

    with browser_page(server[0], title, width=1600, height=1000) as page:
        palette = open_graph(page)
        expect(
            page.get_by_role("region", name="Diagram canvas").get_by_role(
                "button", name="Lab appliance", exact=True
            )
        ).to_be_visible()
        page.get_by_role("button", name="New graph").click()
        palette.get_by_role("button", name="Lab appliance", exact=True).click()
        expect(
            page.get_by_role("region", name="Diagram canvas").get_by_role(
                "button", name="Lab appliance", exact=True
            )
        ).to_have_attribute("data-kind", "custom")


@pytest.mark.parametrize(
    "content",
    [
        b'<svg xmlns="http://www.w3.org/2000/svg"><image href="https://example.invalid/icon.png" width="24" height="24"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><script>window.__testIcon = true</script></svg>',
    ],
)
def test_custom_svg_with_active_or_external_content_is_refused(server, content):
    title = "Safe component import " + ("script" if b"<script>" in content else "external")
    case = make_case(server, title, "Host,Account\nWK-01,alex\n")
    with browser_page(server[0], title) as page:
        palette = open_graph(page)
        import_icon(palette, "External icon", content)
        expect(palette.get_by_role("status")).to_contain_text("unsupported", ignore_case=True)
        assert (
            page.request.get(f"{server[0]}/api/cases/{case}/graph/components").json()["components"]
            == []
        )


def test_expanded_network_component_palette_is_searchable(server):
    title = "Network symbol search"
    make_case(server, title, "Host,Account\nWK-01,alex\n")
    with browser_page(server[0], title) as page:
        palette = open_graph(page)
        search = palette.get_by_label("Find a component")
        search.fill("load")
        expect(palette.get_by_role("button", name="Load balancer", exact=True)).to_be_visible(
            timeout=2000
        )
        palette.get_by_role("button", name="Load balancer", exact=True).click()
        expect(
            page.get_by_role("region", name="Diagram canvas").get_by_role(
                "button", name="Load balancer"
            )
        ).to_have_attribute("data-kind", "load-balancer")


def test_raster_component_and_builtin_conversion(server):
    title = "Raster icon"
    case = make_case(server, title, "Host,Account\nWK-01,alex\n")
    # A small RGBA PNG fixture.

    source = io.BytesIO()
    Image.new("RGBA", (20, 20), (30, 150, 200, 255)).save(source, format="PNG")
    with browser_page(server[0], title) as page:
        palette = open_graph(page)
        import_icon(palette, "Team symbol", source.getvalue(), "team.png", "image/png")
        expect(palette.get_by_role("button", name="Team symbol", exact=True)).to_be_visible()
        palette.get_by_role("button", name="Server", exact=True).click()
        page.get_by_label("Component type").select_option(label="Team symbol (custom)")
        node = page.get_by_role("region", name="Diagram canvas").get_by_role(
            "button", name="Server", exact=True
        )
        expect(node).to_have_attribute("data-kind", "custom")
        page.get_by_label("Component type").select_option(label="Laptop")
        expect(node).to_have_attribute("data-kind", "laptop")
        page.get_by_label("Graph name").fill("Changed type")
        page.get_by_role("button", name="Save graph").click()
        expect(page.get_by_text("Saved in this case")).to_be_visible()
        data = page.request.get(f"{server[0]}/api/cases/{case}/graph/diagrams").json()["graphs"][0][
            "nodes"
        ][0]
        assert data["kind"] == "laptop" and "component_id" not in data
        page.once("dialog", lambda dialog: dialog.accept())
        palette.get_by_role("button", name="Remove component Team symbol").click()
        expect(palette.get_by_role("button", name="Team symbol", exact=True)).to_have_count(0)


def test_component_search_and_library_are_reset_on_case_switch(server):
    title = "First case components"
    other = "Second case components"
    make_case(server, title, "Host,Account\nWK-01,alex\n")
    make_case(server, other, "Host,Account\nWK-02,sam\n")
    with browser_page(server[0], title, width=1600, height=1000) as page:
        palette = open_graph(page)
        import_icon(palette, "Case one symbol", SAFE_ICON)
        expect(palette.get_by_role("button", name="Case one symbol", exact=True)).to_be_visible()
        palette.get_by_label("Find a component").fill("Case one symbol")
        page.get_by_role("tab", name="Cases", exact=True).click()
        page.locator(f'tr:has(td:text-is("{other}")) td').first.dblclick()
        expect(page.locator("#casecombo-label")).to_contain_text(other)
        palette = open_graph(page)
        expect(palette.get_by_label("Find a component")).to_have_value("")
        expect(palette.get_by_role("button", name="Case one symbol", exact=True)).to_have_count(0)
        expect(palette.locator("#diagram-component-status")).to_have_text("")
        expect(page.get_by_label("Graph name")).to_have_value("")
