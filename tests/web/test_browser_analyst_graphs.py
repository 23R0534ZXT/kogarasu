"""Create and reopen a source-linked diagram from the Host graph view."""

from xml.etree import ElementTree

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


def test_network_stencil_and_direct_connections_can_be_saved(server):
    title = "Network diagram review"
    make_case(server, title, "Host,Account\nWK-01,alex\n")
    with browser_page(server[0], title, width=1600, height=1000) as page:
        command(page, "show-graph", menu="findings")
        page.get_by_label("Graph scope").select_option(label="My graphs")
        canvas = page.get_by_role("region", name="Diagram canvas")
        palette = page.get_by_role("region", name="Diagram components")
        palette.get_by_role("button", name="Firewall", exact=True).click()
        palette.get_by_role("button", name="Server", exact=True).click()
        expect(canvas.get_by_role("button", name="Firewall", exact=True)).to_be_visible()
        page.get_by_label("Node details").fill("Inventory service")
        page.get_by_label("Node details").press("Tab")
        page.get_by_role("button", name="Connect on canvas").click()
        canvas.get_by_role("button", name="Firewall", exact=True).click()
        expect(page.get_by_text("Server → Firewall", exact=True)).to_be_visible()
        page.get_by_role("button", name="Undo", exact=True).click()
        expect(page.get_by_text("Server → Firewall", exact=True)).to_have_count(0)
        page.get_by_role("button", name="Redo", exact=True).click()
        expect(page.get_by_text("Server → Firewall", exact=True)).to_be_visible()
        page.get_by_label("Graph name").fill("Network inventory")
        page.get_by_role("button", name="Save graph", exact=True).click()
        expect(page.get_by_text("Saved in this case")).to_be_visible()
        page.get_by_role("button", name="New graph", exact=True).click()
        page.get_by_label("Saved graphs").select_option(label="Network inventory")
        expect(canvas.get_by_role("button", name="Server", exact=True)).to_have_attribute(
            "data-kind", "server"
        )
        canvas.get_by_role("button", name="Server", exact=True).click()
        expect(page.get_by_label("Node details")).to_have_value("Inventory service")
        page.get_by_role("button", name="Zoom in", exact=True).click()
        expect(page.get_by_label("Diagram zoom")).to_have_text("125%")
        page.get_by_role("button", name="Fit diagram").click()
        with page.expect_download() as export:
            page.get_by_role("button", name="Export SVG", exact=True).click()
        assert export.value.suggested_filename.endswith(".svg")


def test_network_template_populates_an_editable_topology(server):
    title = "Topology template review"
    make_case(server, title, "Host,Account\nWK-01,alex\n")
    with browser_page(server[0], title, width=1600, height=1000) as page:
        command(page, "show-graph", menu="findings")
        page.get_by_label("Graph scope").select_option(label="My graphs")
        page.get_by_role("button", name="Network topology template").click()
        canvas = page.get_by_role("region", name="Diagram canvas")
        expect(canvas.locator('[data-kind="zone"]')).to_have_count(2)
        expect(canvas.locator('[data-kind="switch"]')).to_have_count(1)
        expect(canvas.locator('[data-kind="firewall"]')).to_have_count(1)
        expect(page.get_by_label("Graph name")).to_have_value("Network topology")
        page.get_by_role("button", name="Undo", exact=True).click()
        expect(canvas.get_by_role("button")).to_have_count(0)


def test_moving_a_network_zone_carries_the_enclosed_components(server):
    title = "Zone movement review"
    make_case(server, title, "Host,Account\nWK-01,alex\n")
    with browser_page(server[0], title, width=1600, height=1000) as page:
        command(page, "show-graph", menu="findings")
        page.get_by_label("Graph scope").select_option(label="My graphs")
        page.get_by_role("button", name="Network topology template").click()
        canvas = page.get_by_role("region", name="Diagram canvas")
        zone = canvas.get_by_role("button", name="Perimeter zone", exact=True)
        gateway = canvas.get_by_role("button", name="Gateway", exact=True)
        outside = canvas.get_by_role("button", name="Core switch", exact=True)
        start = [node.evaluate("n=>parseInt(n.style.left)") for node in (zone, gateway, outside)]
        zone.focus()
        zone.press("Shift+ArrowRight")
        moved = [node.evaluate("n=>parseInt(n.style.left)") for node in (zone, gateway, outside)]
        assert moved == [start[0] + 40, start[1] + 40, start[2]]
        page.get_by_role("button", name="Undo", exact=True).click()
        assert [
            node.evaluate("n=>parseInt(n.style.left)") for node in (zone, gateway, outside)
        ] == start


def test_network_connections_remain_editable_and_export_real_images(server):
    title = "Network exports"
    make_case(server, title, "Host,Account\nWK-01,alex\n")
    with browser_page(server[0], title, width=1600, height=1000) as page:
        command(page, "show-graph", menu="findings")
        page.get_by_label("Graph scope").select_option(label="My graphs")
        page.get_by_role("button", name="Network topology template").click()
        canvas = page.get_by_role("region", name="Diagram canvas")
        page.get_by_role("button", name="External network → Gateway · WAN", exact=True).click()
        page.get_by_label("Connect to").select_option(label="Core switch")
        page.get_by_label("Relationship label").fill("A & B <review>")
        page.get_by_label("Routing").select_option("curved")
        page.locator("#diagram-direction").select_option("none")
        page.get_by_label("Dashed", exact=True).check()
        expect(page.get_by_role("button", name="Update connection", exact=True)).to_be_visible(
            timeout=2000
        )
        page.get_by_role("button", name="Update connection", exact=True).click()
        expect(page.get_by_text("External network → Gateway · WAN", exact=True)).to_have_count(0)
        expect(
            page.get_by_text("External network → Core switch · A & B <review>", exact=True)
        ).to_be_visible()
        assert canvas.locator("path.diagram-wire[stroke-dasharray]").count() == 1
        with page.expect_download() as exported:
            page.get_by_role("button", name="Export SVG", exact=True).click()
        svg = ElementTree.parse(exported.value.path())
        assert svg.getroot().tag.endswith("svg")
        assert "A & B <review>" in "".join(svg.getroot().itertext())
        with page.expect_download() as exported:
            page.get_by_role("button", name="Export PNG", exact=True).click()
        assert exported.value.path().read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def test_fit_includes_far_apart_nodes_and_exports_distinct_long_labels(server):
    title = "Large diagram"
    case = make_case(server, title, "Host,Account\nWK-01,alex\n")
    names = [
        "Common workstation inventory label with suffix A",
        "Common workstation inventory label with suffix B",
    ]
    with browser_page(server[0], title, width=1366, height=900) as page:
        response = page.request.post(
            f"{server[0]}/api/cases/{case}/graph/diagrams",
            data={
                "name": "Wide diagram",
                "nodes": [
                    {"id": "a" * 32, "label": names[0], "x": 0, "y": 0},
                    {"id": "b" * 32, "label": names[1], "x": 7900, "y": 7500},
                ],
                "edges": [{"source": "a" * 32, "target": "b" * 32, "label": "Related"}],
            },
        )
        assert response.ok
        command(page, "show-graph", menu="findings")
        page.get_by_label("Graph scope").select_option(label="My graphs")
        canvas = page.get_by_role("region", name="Diagram canvas")
        expect(canvas.get_by_role("button", name=names[1], exact=True)).to_be_attached()
        page.get_by_role("button", name="Fit diagram").click()
        viewport = canvas.bounding_box()
        last = canvas.get_by_role("button", name=names[1], exact=True).bounding_box()
        assert last["x"] + last["width"] <= viewport["x"] + viewport["width"]
        assert last["y"] + last["height"] <= viewport["y"] + viewport["height"]
        zoom_before = float(page.locator("#diagram-stage").evaluate("node=>node.style.zoom"))
        page.get_by_role("button", name="Zoom out").click()
        zoom_after = float(page.locator("#diagram-stage").evaluate("node=>node.style.zoom"))
        assert zoom_after < zoom_before
        with page.expect_download() as exported:
            page.get_by_role("button", name="Export SVG").click()
        texts = "".join(ElementTree.parse(exported.value.path()).getroot().itertext())
        assert all(name in texts for name in names)


def test_small_screen_can_reach_canvas_and_properties(server):
    title = "Compact diagram"
    make_case(server, title, "Host,Account\nWK-01,alex\n")
    with browser_page(server[0], title, width=390, height=700) as page:
        command(page, "show-graph", menu="findings")
        page.get_by_label("Graph scope").select_option(label="My graphs")
        page.get_by_role("button", name="Network topology template").click()
        canvas = page.get_by_role("region", name="Diagram canvas")
        canvas.scroll_into_view_if_needed()
        page.get_by_role("button", name="Fit diagram").click()
        gateway = canvas.get_by_role("button", name="Gateway", exact=True)
        gateway.scroll_into_view_if_needed()
        gateway.click()
        details = page.get_by_label("Node details")
        details.scroll_into_view_if_needed()
        details.fill("Perimeter review")
        details.press("Tab")
        expect(details).to_have_value("Perimeter review")
        bounds = details.bounding_box()
        assert 0 <= bounds["y"] and bounds["y"] + bounds["height"] <= 700


def test_stencil_drag_and_zone_properties_persist(server):
    title = "Drag components"
    case = make_case(server, title, "Host,Account\nWK-01,alex\n")
    with browser_page(server[0], title, width=1600, height=1000) as page:
        command(page, "show-graph", menu="findings")
        page.get_by_label("Graph scope").select_option(label="My graphs")
        canvas = page.get_by_role("region", name="Diagram canvas")
        palette = page.get_by_role("region", name="Diagram components")
        palette.get_by_role("button", name="Router", exact=True).drag_to(
            canvas, target_position={"x": 300, "y": 160}
        )
        router = canvas.get_by_role("button", name="Router", exact=True)
        expect(router).to_be_visible()
        assert router.evaluate("node=>parseInt(node.style.left)") >= 230
        palette.get_by_role("button", name="Zone", exact=True).click()
        page.locator("#diagram-zone-width").fill("680")
        page.locator("#diagram-zone-width").press("Tab")
        page.locator("#diagram-zone-height").fill("340")
        page.locator("#diagram-zone-height").press("Tab")
        page.get_by_label("Graph name").fill("Zones and routers")
        page.get_by_role("button", name="Save graph").click()
        expect(page.get_by_text("Saved in this case")).to_be_visible()
        data = page.request.get(f"{server[0]}/api/cases/{case}/graph/diagrams").json()["graphs"][0]
        zone = next(node for node in data["nodes"] if node["kind"] == "zone")
        assert (zone["width"], zone["height"]) == (680, 340)


def test_draw_connection_directly_from_a_component_port(server):
    title = "Port connection"
    make_case(server, title, "Host,Account\nWK-01,alex\n")
    with browser_page(server[0], title, width=1600, height=1000) as page:
        command(page, "show-graph", menu="findings")
        page.get_by_label("Graph scope").select_option(label="My graphs")
        canvas = page.get_by_role("region", name="Diagram canvas")
        palette = page.get_by_role("region", name="Diagram components")
        palette.get_by_role("button", name="Router", exact=True).click()
        palette.get_by_role("button", name="Switch", exact=True).click()
        source = canvas.get_by_role("button", name="Router", exact=True)
        target = canvas.get_by_role("button", name="Switch", exact=True)
        source.click()
        port = source.locator(".node-port")
        expect(port).to_be_visible(timeout=1500)
        a, b = port.bounding_box(), target.bounding_box()
        page.mouse.move(a["x"] + a["width"] / 2, a["y"] + a["height"] / 2)
        page.mouse.down()
        page.mouse.move(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2, steps=10)
        page.mouse.up()
        expect(page.get_by_text("Router → Switch", exact=True)).to_be_visible()


def test_diagram_component_types_are_alphabetical_and_actor_is_editable(server):
    title = "Descriptive actor diagram"
    make_case(server, title, "Host,Account\nWK-01,alex\n")
    with browser_page(server[0], title, width=1600, height=1000) as page:
        command(page, "show-graph", menu="findings")
        page.get_by_label("Graph scope").select_option(label="My graphs")
        page.get_by_role("region", name="Diagram components").get_by_role(
            "button", name="Attacker", exact=True
        ).click(timeout=2000)
        types = page.get_by_label("Component type").locator("option").all_text_contents()
        assert types == sorted(types, key=str.casefold)
        page.get_by_label("Selected node name").fill("Unidentified actor")
        page.get_by_role("button", name="Rename node").click()
        node = page.get_by_role("region", name="Diagram canvas").get_by_role(
            "button", name="Unidentified actor"
        )
        expect(node).to_have_attribute("data-kind", "attacker")
        page.get_by_label("Graph name").fill("Actor review")
        page.get_by_role("button", name="Save graph").click()
        expect(page.get_by_text("Saved in this case")).to_be_visible()
        page.get_by_role("button", name="New graph").click()
        page.get_by_label("Saved graphs").select_option(label="Actor review")
        expect(node).to_have_attribute("data-kind", "attacker")


def test_graph_marquee_group_movement_delete_and_undo(server):
    title = "Group diagram editing"
    case = make_case(server, title, "Host,Account\nWK-01,alex\n")
    with browser_page(server[0], title, width=1800, height=1100) as page:
        response = page.request.post(
            f"{server[0]}/api/cases/{case}/graph/diagrams",
            data={
                "name": "Diagram groups",
                "nodes": [
                    {"id": key * 32, "kind": "generic", "label": label, "x": x, "y": y}
                    for key, label, x, y in (
                        ("a", "Alpha", 40, 50),
                        ("b", "Beta", 270, 50),
                        ("c", "Gamma", 40, 260),
                    )
                ],
                "edges": [{"source": "a" * 32, "target": "c" * 32, "label": "Evidence link"}],
            },
        )
        assert response.ok
        command(page, "show-graph", menu="findings")
        page.get_by_label("Graph scope").select_option(label="My graphs")
        canvas = page.get_by_role("region", name="Diagram canvas")
        alpha, beta, gamma = [
            canvas.get_by_role("button", name=name) for name in ("Alpha", "Beta", "Gamma")
        ]
        expect(alpha).to_be_visible()
        a, b = alpha.bounding_box(), beta.bounding_box()
        page.mouse.move(a["x"] - 10, a["y"] - 10)
        page.mouse.down()
        page.mouse.move(b["x"] + b["width"] + 10, b["y"] + b["height"] + 10, steps=10)
        page.mouse.up()
        expect(alpha).to_have_attribute("aria-pressed", "true")
        expect(beta).to_have_attribute("aria-pressed", "true")
        expect(gamma).to_have_attribute("aria-pressed", "false")
        expect(page.locator("#diagram-selection-title")).to_have_text("2 components selected")
        page.mouse.move(a["x"] + 20, a["y"] + 15)
        page.mouse.down()
        page.mouse.move(a["x"] + 60, a["y"] + 65, steps=8)
        page.mouse.up()
        assert alpha.bounding_box()["x"] == a["x"] + 40
        assert beta.bounding_box()["y"] == b["y"] + 50
        gamma.click(modifiers=["Shift"])
        expect(gamma).to_have_attribute("aria-pressed", "true")
        beta.click(modifiers=["Control"])
        expect(beta).to_have_attribute("aria-pressed", "false")
        page.keyboard.press("Delete")
        expect(alpha).to_have_count(0)
        expect(gamma).to_have_count(0)
        expect(beta).to_have_count(1)
        expect(page.get_by_text("Alpha → Gamma · Evidence link", exact=True)).to_have_count(0)
        page.get_by_role("button", name="Undo", exact=True).click()
        expect(alpha).to_have_count(1)
        expect(gamma).to_have_count(1)
        expect(page.get_by_text("Alpha → Gamma · Evidence link", exact=True)).to_be_visible()


def test_more_diagram_templates_are_editable_and_persist(server):
    title = "Evidence template review"
    make_case(server, title, "Host,Account\nWK-01,alex\n")
    with browser_page(server[0], title, width=1600, height=1000) as page:
        command(page, "show-graph", menu="findings")
        page.get_by_label("Graph scope").select_option(label="My graphs")
        palette = page.get_by_role("region", name="Diagram components")
        assert palette.get_by_role("button", name="template").count() >= 7
        palette.get_by_role("button", name="Evidence custody template").click(timeout=2000)
        canvas = page.get_by_role("region", name="Diagram canvas")
        source = canvas.get_by_role("button", name="Original evidence")
        expect(source).to_be_visible()
        source.click()
        page.get_by_label("Selected node name").fill("Collected archive")
        page.get_by_role("button", name="Rename node").click()
        page.get_by_role("button", name="Save graph").click()
        expect(page.get_by_text("Saved in this case")).to_be_visible()
        page.get_by_role("button", name="New graph").click()
        page.get_by_label("Saved graphs").select_option(label="Evidence custody")
        expect(canvas.get_by_role("button", name="Collected archive")).to_be_visible()
