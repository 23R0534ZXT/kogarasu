"""Named diagrams and their original row references travel with the case."""

import copy

import pytest
from fastapi.testclient import TestClient

from fireblade.web.server import create_app

HOST = "a" * 32
ACCOUNT = "b" * 32


@pytest.fixture
def graph_case(tmp_path):
    app = create_app(tmp_path / "cases")
    with TestClient(app) as client:
        library = app.state.library
        case = library.create_case("Named diagrams", "", "windows")["id"]
        events = tmp_path / "evidence" / "events.csv"
        events.parent.mkdir()
        events.write_text("Host,Account\nWORKSTATION,alex\n")
        library.import_source(case, events, organization="files")
        base = f"/api/cases/{case}"
        reference = client.get(base + "/timeline/row/0/1").json()["reference"]
        graph = {
            "name": "Login investigation",
            "nodes": [
                {"id": HOST, "label": "WORKSTATION", "x": 20, "y": 45, "reference": reference},
                {"id": ACCOUNT, "label": "alex", "x": 380, "y": 90},
            ],
            "edges": [{"source": ACCOUNT, "target": HOST, "label": "logged on"}],
        }
        yield client, library, case, base, graph


def test_independent_named_diagrams_survive_portable_transfer(graph_case):
    client, library, case, base, graph = graph_case
    url = base + "/graph/diagrams"
    assert client.get(url).json() == {"graphs": []}
    first = client.post(url, json=graph).raise_for_status().json()
    other = client.post(url, json={"name": "An alternate reading", "nodes": [], "edges": []})
    other.raise_for_status()
    assert first["nodes"] == graph["nodes"] and first["edges"] == graph["edges"]
    first["nodes"][0].update(
        label="Workstation A",
        x=75,
        y=200,
        kind="workstation",
        accent="blue",
        details="Workstation identified in the login record.",
    )
    zone = {
        "id": "c" * 32,
        "label": "Office",
        "kind": "zone",
        "x": 15,
        "y": 30,
        "width": 900,
        "height": 400,
        "accent": "cyan",
    }
    first["nodes"].append(zone)
    first["edges"][0].update(route="orthogonal", direction="both", accent="purple", dashed=True)
    changed = client.post(url, json=first).raise_for_status().json()
    assert changed["nodes"] == first["nodes"] and changed["edges"] == first["edges"]
    assert client.get(url).json()["graphs"] == [changed, other.json()]
    assert changed["revision"] != first["revision"]
    assert client.post(url, json=first).status_code == 409
    current = case
    for _ in range(2):
        library.export_package(current)
        current = library.import_package(library.package_file(current))["id"]
        copied_base = f"/api/cases/{current}"
        diagrams = client.get(copied_base + "/graph/diagrams").raise_for_status().json()["graphs"]
        assert [item["name"] for item in diagrams] == [
            "Login investigation",
            "An alternate reading",
        ]
        node = diagrams[0]["nodes"][0]
        assert {k: v for k, v in node.items() if k != "reference"} == {
            k: v for k, v in changed["nodes"][0].items() if k != "reference"
        }
        assert diagrams[0]["nodes"][1:] == changed["nodes"][1:]
        assert diagrams[0]["revision"] == changed["revision"]
        assert diagrams[0]["edges"] == changed["edges"]
        assert diagrams[1] == other.json()
        proof = client.get(copied_base + "/tracking/source", params=node["reference"])
        assert proof.is_success, proof.text
        assert "WORKSTATION" in proof.json()["values"]


@pytest.mark.parametrize(
    "damage", ["unknown_end", "same_end", "invalid_position", "duplicate_id", "foreign_row"]
)
def test_invalid_diagram_is_rejected_without_overwriting_saved_work(graph_case, damage):
    client, _, _, base, graph = graph_case
    url = base + "/graph/diagrams"
    response = client.post(url, json=graph)
    assert response.status_code == 200
    saved = response.json()
    broken = copy.deepcopy(saved)
    if damage == "unknown_end":
        broken["edges"][0]["target"] = "c" * 32
    elif damage == "same_end":
        broken["edges"][0]["target"] = ACCOUNT
    elif damage == "invalid_position":
        broken["nodes"][1]["x"] = -400000000
    elif damage == "duplicate_id":
        broken["nodes"][1]["id"] = HOST
    else:
        broken["nodes"][0]["reference"]["record"] = "../outside-case"
    assert client.post(url, json=broken).status_code == 400
    assert client.get(url).json()["graphs"] == [saved]


def test_documented_styles_round_trip_through_the_api(graph_case):
    client, _, _, base, _ = graph_case
    kinds = (
        "generic",
        "workstation",
        "server",
        "router",
        "switch",
        "firewall",
        "cloud",
        "database",
        "user",
        "storage",
        "document",
        "network",
        "zone",
        "zone",
        "zone",
    )
    accents = ("slate", "blue", "cyan", "green", "amber", "red", "purple")
    routes = ("straight", "orthogonal", "curved")
    directions = ("forward", "both", "none")
    nodes = [
        {
            "id": f"{number:032x}",
            "label": kind,
            "kind": kind,
            "x": 5 * number,
            "y": 20,
            "accent": accents[number % len(accents)],
        }
        for number, kind in enumerate(kinds)
    ]
    nodes[0]["details"] = "é" * 500
    nodes[1]["details"] = ""
    nodes[-3]["width"] = 160
    nodes[-2]["height"] = 100
    nodes[-1].update(width=2200, height=1800)
    edges = [
        {
            "source": left["id"],
            "target": right["id"],
            "label": "connection",
            "route": routes[i % len(routes)],
            "direction": directions[i % len(directions)],
            "accent": accents[i % len(accents)],
            "dashed": bool(i % 2),
        }
        for i, (left, right) in enumerate(zip(nodes, nodes[1:]))
    ]
    diagram = {"name": "Network inventory", "nodes": nodes, "edges": edges}
    url = base + "/graph/diagrams"
    saved = client.post(url, json=diagram).raise_for_status().json()
    assert saved["nodes"] == nodes and saved["edges"] == edges
    assert client.get(url).raise_for_status().json()["graphs"] == [saved]


def test_invalid_styles_preserve_the_graph_and_its_revision(graph_case):
    client, _, _, base, graph = graph_case
    url = base + "/graph/diagrams"
    saved = client.post(url, json=graph).raise_for_status().json()
    changes = {
        "nodes": [
            {"kind": "unknown-hardware"},
            {"kind": None},
            {"accent": "orange"},
            {"accent": ["blue"]},
            {"details": "x" * 501},
            {"details": "before\0after"},
            {"details": 5},
            {"width": 160},
            {"kind": "server", "height": 100},
            {"kind": "zone", "width": 159},
            {"kind": "zone", "width": 2201},
            {"kind": "zone", "height": 99},
            {"kind": "zone", "height": 1801},
            {"kind": "zone", "width": 320.5},
            {"kind": "zone", "height": "480"},
        ],
        "edges": [
            {"route": "loop"},
            {"direction": "reverse"},
            {"accent": "orange"},
            {"dashed": 1},
            {"dashed": "false"},
            {"dashed": None},
        ],
    }
    for field, variants in changes.items():
        for variant in variants:
            draft = copy.deepcopy(saved)
            draft[field][0].update(variant)
            assert client.post(url, json=draft).status_code == 400, variant
    assert client.get(url).json()["graphs"] == [saved]


def test_manual_actor_round_trips_through_a_portable_case(graph_case):
    client, library, case, base, graph = graph_case
    graph["nodes"][1].update(kind="attacker", label="Unidentified actor", details="Analyst note")
    saved = client.post(base + "/graph/diagrams", json=graph).raise_for_status().json()
    library.export_package(case)
    reopened = library.import_package(library.package_file(case))["id"]
    diagrams = client.get(f"/api/cases/{reopened}/graph/diagrams").raise_for_status().json()
    assert diagrams["graphs"][0]["nodes"][1] == saved["nodes"][1]
