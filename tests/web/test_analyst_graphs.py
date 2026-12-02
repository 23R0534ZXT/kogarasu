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
    first["nodes"][0].update(label="Workstation A", x=75, y=200)
    changed = client.post(url, json=first).raise_for_status().json()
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
        assert (node["label"], node["x"], node["y"]) == ("Workstation A", 75, 200)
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
