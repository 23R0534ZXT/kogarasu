"""New catalogue, template and toolbar journeys for the 0.18.1 graph qualification."""

import re
from itertools import combinations
from xml.etree import ElementTree

import pytest
from _audit import command
from _browser import browser_page
from conftest import make_case
from playwright.sync_api import expect

# Independent user-facing expectations. Do not derive the expected catalogue or
# template edges from the JavaScript constants or the backend kind enumerations.
CATALOGUE = (
    ("Access point", "access-point"),
    ("Alert", "alert"),
    ("Application", "application"),
    ("Attacker", "attacker"),
    ("Certificate", "certificate"),
    ("Cloud", "cloud"),
    ("Container", "container"),
    ("Database", "database"),
    ("Disk", "disk"),
    ("DNS", "dns"),
    ("Document", "document"),
    ("Endpoint", "endpoint"),
    ("File", "file"),
    ("Firewall", "firewall"),
    ("Generic", "generic"),
    ("Identity", "identity"),
    ("Internet", "internet"),
    ("Laptop", "laptop"),
    ("Load balancer", "load-balancer"),
    ("Log", "log"),
    ("Mail", "mail"),
    ("Mobile", "mobile"),
    ("Network", "network"),
    ("Printer", "printer"),
    ("Process", "process"),
    ("Proxy", "proxy"),
    ("Repository", "repository"),
    ("Router", "router"),
    ("Sensor", "sensor"),
    ("Server", "server"),
    ("Storage", "storage"),
    ("Subnet", "subnet"),
    ("Switch", "switch"),
    ("User", "user"),
    ("Virtual machine", "virtual-machine"),
    ("VPN", "vpn"),
    ("Workstation", "workstation"),
    ("Zone", "zone"),
)
COLOURS = (
    ("slate", "#8294a8", "rgb(130, 148, 168)"),
    ("blue", "#2589ce", "rgb(37, 137, 206)"),
    ("cyan", "#0896a6", "rgb(8, 150, 166)"),
    ("green", "#23976d", "rgb(35, 151, 109)"),
    ("amber", "#ca8b21", "rgb(202, 139, 33)"),
    ("red", "#d2635e", "rgb(210, 99, 94)"),
    ("purple", "#9679d3", "rgb(150, 121, 211)"),
)
TEMPLATES = (
    (
        "Event chronology",
        (
            ("Earlier observation", "log"),
            ("Later observation", "log"),
            ("Unresolved interval", "generic"),
            ("Chronology notes", "document"),
        ),
        (
            ("Earlier observation", "Later observation", "Compare times", False),
            ("Later observation", "Unresolved interval", "Review gap", False),
            ("Later observation", "Chronology notes", "Document", False),
        ),
    ),
    (
        "Identity review",
        (
            ("Account under review", "identity"),
            ("Observed endpoint", "workstation"),
            ("Authentication record", "log"),
            ("Corroborating record", "document"),
        ),
        (
            ("Observed endpoint", "Account under review", "Review", False),
            ("Authentication record", "Account under review", "Compare", False),
            ("Corroborating record", "Account under review", "Corroborate", False),
        ),
    ),
    (
        "Process provenance",
        (
            ("Process under review", "process"),
            ("Parent candidate", "process"),
            ("Creation record", "log"),
            ("Image metadata", "file"),
        ),
        (
            ("Parent candidate", "Process under review", "Unconfirmed", True),
            ("Creation record", "Process under review", "Corroborate", False),
            ("Image metadata", "Process under review", "Compare", False),
        ),
    ),
    (
        "Hypothesis review",
        (
            ("Working hypothesis", "generic"),
            ("Supporting observation", "document"),
            ("Conflicting observation", "document"),
            ("Open question", "generic"),
        ),
        (
            ("Supporting observation", "Working hypothesis", "Review support", False),
            ("Conflicting observation", "Working hypothesis", "Review conflict", False),
            ("Open question", "Working hypothesis", "Unresolved", True),
        ),
    ),
    (
        "Asset inventory",
        (
            ("Asset register", "network"),
            ("System under review", "server"),
            ("Application inventory", "application"),
            ("Inventory source", "document"),
        ),
        (
            ("System under review", "Asset register", "Inventory", False),
            ("Application inventory", "Asset register", "Inventory", False),
            ("Inventory source", "Asset register", "Cite", False),
        ),
    ),
)


def open_diagram(page):
    command(page, "show-graph", menu="findings")
    page.get_by_label("Graph scope").select_option(label="My graphs")
    expect(page.locator("#analyst-workspace")).not_to_have_attribute("inert", "")
    return page.get_by_role("region", name="Diagram canvas")


def models(page, base, identifier):
    response = page.request.get(f"{base}/api/cases/{identifier}/graph/diagrams")
    assert response.ok, response.text()
    return response.json()["graphs"]


def save_diagram(page, base, identifier, name=None):
    if name is not None:
        page.get_by_label("Graph name").fill(name)
    with page.expect_response(
        lambda response: response.url == f"{base}/api/cases/{identifier}/graph/diagrams"
        and response.request.method == "POST"
    ) as saved:
        page.get_by_role("button", name="Save graph", exact=True).click()
    assert saved.value.ok, saved.value.text()
    expect(page.locator("#diagram-status")).to_have_text("Saved in this case")
    result = saved.value.json()
    assert (
        next(item for item in models(page, base, identifier) if item["id"] == result["id"])
        == result
    )
    return result


def node_positions(canvas):
    return canvas.locator(".diagram-node").evaluate_all("""nodes => Object.fromEntries(nodes.map(node => [
      node.dataset.point, {x:parseFloat(node.style.left),y:parseFloat(node.style.top),
        width:parseFloat(node.style.width),height:parseFloat(node.style.height)}
    ]))""")


def assert_canvas_model(canvas, model):
    expect(canvas.locator(".diagram-node")).to_have_count(len(model["nodes"]))
    positions = node_positions(canvas)
    assert set(positions) == {node["id"] for node in model["nodes"]}
    for node in model["nodes"]:
        button = canvas.locator(f'[data-point="{node["id"]}"]')
        expect(button).to_have_attribute("data-kind", node["kind"])
        expect(button).to_have_attribute("aria-label", node["label"])
        assert positions[node["id"]] == {
            "x": node["x"],
            "y": node["y"],
            "width": node.get("width", 202),
            "height": node.get("height", 72),
        }


def connect(
    page,
    canvas,
    source,
    target,
    label,
    route="orthogonal",
    direction="forward",
    colour="blue",
    dashed=False,
):
    canvas.get_by_role("button", name=source, exact=True).click()
    page.get_by_label("Connect to", exact=True).select_option(label=target)
    page.get_by_label("Relationship label").fill(label)
    page.get_by_label("Routing", exact=True).select_option(route)
    page.locator("#diagram-direction").select_option(direction)
    page.get_by_label("Line colour", exact=True).select_option(colour)
    page.get_by_label("Dashed", exact=True).set_checked(dashed)
    page.get_by_role("button", name="Connect nodes", exact=True).click()


def exported_svg(page, model):
    with page.expect_download() as downloaded:
        page.get_by_role("button", name="Export SVG", exact=True).click()
    assert downloaded.value.suggested_filename.endswith(".svg")
    root = ElementTree.parse(downloaded.value.path()).getroot()
    ns = "{http://www.w3.org/2000/svg}"
    assert root.tag == ns + "svg"
    assert root.find(ns + "title").text == model["name"]
    groups = {
        group.find(ns + "title").text: group
        for group in root.iter(ns + "g")
        if group.find(ns + "title") is not None
    }
    assert set(groups) == {node["label"] for node in model["nodes"]}
    colours = {name: colour for name, colour, _ in COLOURS}
    y_offsets = set()
    for node in model["nodes"]:
        group = groups[node["label"]]
        rect = group.find(ns + "rect")
        assert rect.get("stroke") == colours[node["accent"]]
        assert (float(rect.get("width")), float(rect.get("height"))) == (
            node.get("width", 202),
            node.get("height", 72),
        )
        x, y = map(
            float, re.fullmatch(r"translate\((\S+) (\S+)\)", group.get("transform")).groups()
        )
        assert x == node["x"]
        y_offsets.add(y - node["y"])
        assert 0 <= x and x + float(rect.get("width")) <= float(root.get("width"))
        assert 0 <= y and y + float(rect.get("height")) <= float(root.get("height"))
    assert len(y_offsets) == 1 and next(iter(y_offsets)) > 0
    wires = [
        path for path in root.iter(ns + "path") if path.get("class", "").split() == ["diagram-wire"]
    ]
    assert len(wires) == len(model["edges"])
    for wire, edge in zip(wires, model["edges"], strict=True):
        assert wire.get("stroke") == colours[edge["accent"]]
        assert bool(wire.get("stroke-dasharray")) == edge.get("dashed", False)
        assert bool(wire.get("marker-end")) == (edge["direction"] != "none")
        assert bool(wire.get("marker-start")) == (edge["direction"] == "both")
        assert wire.get("d", "").startswith("M")
        assert edge["label"] in "".join(root.itertext())
    return root


def test_visible_catalogue_keeps_every_type_icon_and_link_across_cases(server):
    title, other_title = "Complete visible stencil catalogue", "Independent graph catalogue case"
    identifier = make_case(server, title, "Host,Message\nLAB,Source record\n")
    other = make_case(server, other_title, "Host,Message\nOTHER,Separate record\n")
    with browser_page(server[0], title, width=1600, height=1000) as page:
        canvas = open_diagram(page)
        palette = page.get_by_role("region", name="Diagram components")
        expect(palette.locator("[data-stencil]")).to_have_count(38)
        icons = set()
        for label, kind in CATALOGUE:
            tile = palette.get_by_role("button", name=label, exact=True)
            expect(tile).to_have_attribute("data-stencil", kind)
            tile.click()
            node = canvas.get_by_role("button", name=label, exact=True)
            expect(node).to_have_attribute("data-kind", kind)
            icons.add(node.locator(".node-icon svg").inner_html())
        assert len(icons) == 38
        connect(page, canvas, "Workstation", "Server", "Requests service", "straight")
        connect(page, canvas, "Server", "Database", "Stores records", direction="both")
        connect(page, canvas, "VPN", "Network", "Reviewed boundary", "curved", "none")
        model = save_diagram(page, server[0], identifier, "Catalogue and links")
        assert {(node["label"], node["kind"]) for node in model["nodes"]} == set(CATALOGUE)
        assert len({node["id"] for node in model["nodes"]}) == 38
        assert all(re.fullmatch(r"[0-9a-f]{32}", node["id"]) for node in model["nodes"])
        assert all(node.get("reference") is None for node in model["nodes"])
        assert all(
            isinstance(node[axis], int) and 0 <= node[axis] <= 8000
            for node in model["nodes"]
            for axis in ("x", "y")
        )
        zone = next(node for node in model["nodes"] if node["kind"] == "zone")
        assert (zone["width"], zone["height"]) == (420, 250)
        names = {node["id"]: node["label"] for node in model["nodes"]}
        assert {
            (
                names[edge["source"]],
                names[edge["target"]],
                edge["label"],
                edge["route"],
                edge["direction"],
            )
            for edge in model["edges"]
        } == {
            ("Workstation", "Server", "Requests service", "straight", "forward"),
            ("Server", "Database", "Stores records", "orthogonal", "both"),
            ("VPN", "Network", "Reviewed boundary", "curved", "none"),
        }
        exported_svg(page, model)
        assert models(page, server[0], identifier) == [model]
        page.get_by_role("tab", name="Cases", exact=True).click()
        page.get_by_role("cell", name=other_title, exact=True).dblclick()
        open_diagram(page)
        expect(page.get_by_label("Graph name")).to_have_value("")
        expect(page.locator("#diagram-picker option")).to_have_count(1)
        page.get_by_label("New node name").fill("Foreign sentinel")
        page.get_by_role("button", name="Add node", exact=True).click()
        foreign = save_diagram(page, server[0], other, "Foreign diagram")
        assert [node["label"] for node in foreign["nodes"]] == ["Foreign sentinel"]
        page.get_by_role("tab", name="Cases", exact=True).click()
        page.get_by_role("cell", name=title, exact=True).dblclick()
        canvas = open_diagram(page)
        expect(page.get_by_label("Graph name")).to_have_value("Catalogue and links")
        assert_canvas_model(canvas, model)
        assert models(page, server[0], identifier) == [model]
        assert models(page, server[0], other) == [foreign]
    with browser_page(server[0], title, width=1600, height=1000) as page:
        assert_canvas_model(open_diagram(page), model)
        assert models(page, server[0], identifier) == [model]


@pytest.mark.parametrize(
    "template_name,expected_nodes,expected_edges", TEMPLATES, ids=[item[0] for item in TEMPLATES]
)
def test_unused_review_templates_reopen_their_actual_models(
    server, template_name, expected_nodes, expected_edges
):
    title = "New graph template " + template_name
    identifier = make_case(server, title, "Host,Message\nLAB,Template source\n")
    with browser_page(server[0], title, width=1600, height=1000) as page:
        canvas = open_diagram(page)
        page.get_by_role("button", name=template_name + " template", exact=True).click()
        expect(page.get_by_label("Graph name")).to_have_value(template_name)
        expect(canvas.locator(".diagram-node")).to_have_count(4)
        expect(page.locator("#diagram-links [data-edit-edge]")).to_have_count(3)
        model = save_diagram(page, server[0], identifier)
        assert model["name"] == template_name
        assert re.fullmatch(r"[0-9a-f]{32}", model["revision"])
        assert {(node["label"], node["kind"]) for node in model["nodes"]} == set(expected_nodes)
        assert len({node["id"] for node in model["nodes"]}) == 4
        assert all(node.get("reference") is None for node in model["nodes"])
        names = {node["id"]: node["label"] for node in model["nodes"]}
        assert {
            (names[edge["source"]], names[edge["target"]], edge["label"], edge.get("dashed", False))
            for edge in model["edges"]
        } == set(expected_edges)
        assert {(edge["route"], edge["direction"], edge["accent"]) for edge in model["edges"]} == {
            ("orthogonal", "none", "slate"),
        }
        for left, right in combinations(model["nodes"], 2):
            assert (
                left["x"] + 202 <= right["x"]
                or right["x"] + 202 <= left["x"]
                or left["y"] + 72 <= right["y"]
                or right["y"] + 72 <= left["y"]
            )
        assert_canvas_model(canvas, model)
        exported_svg(page, model)
        assert models(page, server[0], identifier) == [model]
        page.get_by_role("button", name="New graph", exact=True).click()
        expect(canvas.locator(".diagram-node")).to_have_count(0)
        page.get_by_label("Saved graphs").select_option(label=template_name)
        assert_canvas_model(canvas, model)
    with browser_page(server[0], title, width=1600, height=1000) as page:
        assert_canvas_model(open_diagram(page), model)
        assert models(page, server[0], identifier) == [model]


def test_toolbar_snap_duplicate_colour_and_removal_keep_links_and_geometry(server):
    title = "New toolbar geometry and model journey"
    identifier = make_case(server, title, "Host,Message\nLAB,Source for duplicate citation\n")
    with browser_page(server[0], title, width=1600, height=1000) as page:
        page.locator("#body tr[data-row='1'] td").last.click()
        canvas = open_diagram(page)
        palette = page.get_by_role("region", name="Diagram components")
        for label in ("Router", "Server", "Database"):
            palette.get_by_role("button", name=label, exact=True).click()
        router = canvas.get_by_role("button", name="Router", exact=True)
        router.click()
        page.get_by_label("Node details").fill("Reviewed router <R & QA>")
        page.get_by_label("Node details").press("Tab")
        page.get_by_role("button", name="Attach selected analysis row", exact=True).click()
        expect(page.get_by_role("button", name="Open source row 1", exact=True)).to_be_visible()
        connect(
            page, canvas, "Router", "Server", "First hop <R & S>", direction="both", dashed=True
        )
        connect(page, canvas, "Server", "Database", "Stores evidence", "curved", colour="green")
        router.click()
        for name, colour, css in COLOURS:
            page.get_by_label("Colour", exact=True).select_option(name)
            assert (
                router.locator(".node-icon").evaluate("node => getComputedStyle(node).color") == css
            )
            page.locator('#diagram-links [data-edit-edge="0"]').click()
            page.get_by_label("Line colour", exact=True).select_option(name)
            page.get_by_role("button", name="Update connection", exact=True).click()
            expect(canvas.locator("path.diagram-wire").first).to_have_attribute("stroke", colour)
        first = save_diagram(page, server[0], identifier, "Toolbar review")
        original = next(node for node in first["nodes"] if node["label"] == "Router")
        assert (original["x"], original["y"]) == (24, 30)
        assert original["reference"]["line"] == 1

        def drag_node(node, dx, dy):
            node.scroll_into_view_if_needed()
            box = node.bounding_box()
            scale = box["width"] / node.evaluate("node => node.offsetWidth")
            x, y = box["x"] + 15 * scale, box["y"] + 15 * scale
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x + dx * scale, y + dy * scale, steps=8)
            page.mouse.up()

        page.get_by_role("button", name="Snap to grid", exact=True).click()
        expect(page.locator("#diagram-snap")).to_have_attribute("aria-pressed", "true")
        drag_node(router, 13, 67)
        assert {
            key: value
            for key, value in node_positions(canvas)[original["id"]].items()
            if key in ("x", "y")
        } == {"x": 40, "y": 100}
        page.get_by_role("button", name="Snap to grid", exact=True).click()
        expect(page.locator("#diagram-snap")).to_have_attribute("aria-pressed", "false")
        drag_node(router, 7, 9)
        assert {
            key: value
            for key, value in node_positions(canvas)[original["id"]].items()
            if key in ("x", "y")
        } == {"x": 47, "y": 109}
        page.get_by_role("button", name="Duplicate", exact=True).click()
        page.get_by_label("Selected node name").fill("Router copy")
        page.get_by_role("button", name="Rename node", exact=True).click()
        copied = save_diagram(page, server[0], identifier)
        by_name = {node["label"]: node for node in copied["nodes"]}
        assert len(by_name) == 4 and len(copied["edges"]) == 2
        assert by_name["Router copy"]["id"] != original["id"]
        assert (by_name["Router copy"]["x"], by_name["Router copy"]["y"]) == (83, 145)
        for key in ("kind", "accent", "details", "reference"):
            assert by_name["Router copy"][key] == by_name["Router"][key]
        assert by_name["Router copy"]["accent"] == "purple"
        assert (by_name["Server"]["x"], by_name["Server"]["y"]) == (248, 30)
        assert (by_name["Database"]["x"], by_name["Database"]["y"]) == (472, 30)
        exported_svg(page, copied)
        assert models(page, server[0], identifier) == [copied]

        for _ in range(4):
            page.get_by_role("button", name="Zoom in", exact=True).click()
        expect(page.get_by_label("Diagram zoom")).to_have_text("200%")
        canvas.evaluate("node => node.scrollTo(0, 0)")
        assert canvas.evaluate("node => node.scrollWidth - node.clientWidth") >= 120
        page.get_by_role("button", name="Pan", exact=True).click()
        expect(page.locator("#diagram-pan")).to_have_attribute("aria-pressed", "true")
        box = canvas.bounding_box()
        x, y = box["x"] + 240, box["y"] + box["height"] - 35
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x - 120, y, steps=8)
        page.mouse.up()
        assert 118 <= canvas.evaluate("node => node.scrollLeft") <= 122
        assert_canvas_model(canvas, copied)
        page.get_by_role("button", name="Fit from overview", exact=True).click()
        assert canvas.evaluate("node => [node.scrollLeft, node.scrollTop]") == [0, 0]
        bounds = canvas.bounding_box()
        for node in canvas.locator(".diagram-node").all():
            box = node.bounding_box()
            assert (
                bounds["x"] - 1 <= box["x"]
                and box["x"] + box["width"] <= bounds["x"] + bounds["width"] + 1
            )
            assert (
                bounds["y"] - 1 <= box["y"]
                and box["y"] + box["height"] <= bounds["y"] + bounds["height"] + 1
            )
        page.get_by_role("button", name="Pan", exact=True).click()
        expect(page.locator("#diagram-pan")).to_have_attribute("aria-pressed", "false")
        assert models(page, server[0], identifier) == [copied]

        canvas.locator(f'[data-point="{original["id"]}"]').click(position={"x": 15, "y": 12})
        page.get_by_role("button", name="Remove node", exact=True).click()
        remaining = save_diagram(page, server[0], identifier)
        assert {node["label"] for node in remaining["nodes"]} == {
            "Server",
            "Database",
            "Router copy",
        }
        assert [(edge["source"], edge["target"], edge["label"]) for edge in remaining["edges"]] == [
            (by_name["Server"]["id"], by_name["Database"]["id"], "Stores evidence"),
        ]
        canvas.get_by_role("button", name="Router copy", exact=True).click()
        canvas.get_by_role("button", name="Database", exact=True).click(modifiers=["Control"])
        expect(page.locator("#diagram-selection-title")).to_have_text("2 components selected")
        page.get_by_role("button", name="Remove selected components", exact=True).click()
        expect(canvas.locator(".diagram-node")).to_have_count(1)
        expect(canvas.locator("path.diagram-wire")).to_have_count(0)
        page.get_by_role("button", name="Undo", exact=True).click()
        assert_canvas_model(canvas, remaining)
        expect(canvas.locator("path.diagram-wire")).to_have_count(1)
        page.get_by_role("button", name="Redo", exact=True).click()
        final = save_diagram(page, server[0], identifier)
        assert len({model["revision"] for model in (first, copied, remaining, final)}) == 4
        assert {model["id"] for model in (first, copied, remaining, final)} == {first["id"]}
        assert final["nodes"] == [by_name["Server"]] and final["edges"] == []
        exported_svg(page, final)
        assert models(page, server[0], identifier) == [final]
    with browser_page(server[0], title, width=1600, height=1000) as page:
        assert_canvas_model(open_diagram(page), final)
        expect(page.locator("#diagram-count")).to_have_text("1 components · 0 connections")
        assert models(page, server[0], identifier) == [final]
