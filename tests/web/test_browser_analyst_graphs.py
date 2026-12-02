"""Create and reopen a source-linked diagram from the Host graph view."""

from _audit import command
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect


def test_draw_move_save_and_reopen_a_named_graph(server):
    title = "Draw the workstation investigation"
    make_case(server, title, "Host,Account\nWK-01,alex\n")
    with browser_page(server[0], title) as page:
        page.locator("#body tr[data-row='1'] td").last.click()
        command(page, "show-graph", menu="findings")
        scope = page.get_by_label("Graph scope")
        expect(scope.locator("option", has_text="My graphs")).to_have_count(1, timeout=2500)
        scope.select_option(label="My graphs")
        page.get_by_label("Graph name").fill("Workstation access")
        page.get_by_label("New node name").fill("WK-01")
        page.get_by_role("button", name="Add node", exact=True).click()
        page.get_by_role("button", name="Attach selected analysis row").click()
        expect(page.get_by_role("button", name="Open source row 1")).to_be_visible()
        page.get_by_label("New node name").fill("alex")
        page.get_by_role("button", name="Add node", exact=True).click()
        page.get_by_label("Connect to").select_option(label="WK-01")
        page.get_by_label("Relationship label").fill("logged on")
        page.get_by_role("button", name="Connect nodes").click()
        canvas = page.get_by_role("region", name="Diagram canvas")
        alex = canvas.get_by_role("button", name="alex", exact=True)
        start = alex.bounding_box()
        page.mouse.move(start["x"] + 20, start["y"] + 16)
        page.mouse.down()
        page.mouse.move(start["x"] + 83, start["y"] + 64, steps=6)
        page.mouse.up()
        dragged = alex.bounding_box()
        assert dragged["x"] > start["x"] + 55 and dragged["y"] > start["y"] + 40
        alex.press("ArrowRight")
        assert alex.bounding_box()["x"] > dragged["x"]
        position = alex.evaluate("(node) => [node.style.left, node.style.top]")
        page.get_by_label("Selected node name").fill("Alex Morgan")
        page.get_by_role("button", name="Rename node").click()
        with page.expect_response("**/graph/diagrams") as write:
            page.get_by_role("button", name="Save graph", exact=True).click()
        assert write.value.ok
        page.get_by_role("button", name="New graph", exact=True).click()
        expect(canvas.get_by_role("button")).to_have_count(0)
        page.get_by_label("Graph name").fill("Unrelated")
        page.get_by_role("button", name="Save graph", exact=True).click()
        expect(
            page.get_by_label("Saved graphs").locator("option", has_text="Unrelated")
        ).to_have_count(1)

    with browser_page(server[0], title) as page:
        command(page, "show-graph", menu="findings")
        page.get_by_label("Graph scope").select_option(label="My graphs")
        page.get_by_label("Saved graphs").select_option(label="Workstation access")
        canvas = page.get_by_role("region", name="Diagram canvas")
        alex = canvas.get_by_role("button", name="Alex Morgan")
        expect(alex).to_be_visible()
        assert alex.evaluate("(node) => [node.style.left, node.style.top]") == position
        expect(page.get_by_text("Alex Morgan → WK-01 · logged on", exact=True)).to_be_visible()
        canvas.get_by_role("button", name="WK-01", exact=True).click()
        page.get_by_role("button", name="Open source row 1").click()
        expect(page.locator("#body tr[data-row='1']")).to_be_focused()
