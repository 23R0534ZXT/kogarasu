"""The correlation graph cites the structured records that support each relationship."""

import csv
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from fireblade.core import case_workspace as ws
from fireblade.core import collection_organization
from fireblade.web.server import create_app
from fireblade.web.tracking import event_fields

PROCESS = "84a0f4bd-b4fe-4fd7-9e90-d57ed37e6122"
DIGEST = "ab" * 32
COLUMNS = (
    "Timestamp",
    "Host",
    "Account",
    "SourceIP",
    "DestinationIP",
    "RemoteIP",
    "Direction",
    "SHA256",
    "QueryName",
    "ProcessGuid",
    "Message",
)


@pytest.fixture
def evidence(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    rows = {
        "alpha.csv": [
            (
                "10:00:00Z",
                "WK-01",
                "alice",
                "192.0.2.10",
                "198.51.100.10",
                "",
                "outbound",
                DIGEST.upper(),
                "login.example.test",
                PROCESS,
                "Connection",
            ),
            (
                "10:04:00Z",
                "wk-01",
                "Alice",
                "",
                "",
                "203.0.113.11",
                "",
                "",
                "",
                PROCESS,
                "Peer address",
            ),
            (
                "10:20:00Z",
                "WK-01",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "",
                "Later action mentions 203.0.113.99 and unstructured.example.test",
            ),
            ("10:01:00Z", "Unknown", "alice", "", "", "", "", "", "", PROCESS, "Unknown host"),
            ("10:02:00", "WK-01", "", "", "", "", "", "", "", "", "No offset"),
            ("not a date", "WK-01", "", "", "", "", "", "invalid", "", "", "Invalid time"),
            ("10:03:00Z", "WK-01", "", "", "", "", "", "", "", "", "Discarded candidate"),
        ],
        "beta.csv": [
            (
                "10:03:00Z",
                "WK-02",
                "alice",
                "203.0.113.12",
                "192.0.2.11",
                "",
                "inbound",
                "",
                "",
                PROCESS,
                "Independent host",
            ),
        ],
    }
    app = create_app(tmp_path / "cases")
    with TestClient(app) as client:
        library = app.state.library
        case = library.create_case("Structured observations", "", "windows")["id"]
        for name, file_rows in rows.items():
            path = source / name
            with path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(COLUMNS)
                for stamp, *values in file_rows:
                    writer.writerow(
                        (f"2026-10-12T{stamp}" if stamp[0].isdigit() else stamp, *values)
                    )
            library.import_source(case, path, organization="files")
            index = next(
                item["index"] for item in library.case(case)["analyses"] if item["label"] == name
            )
            for row, values in enumerate(file_rows, 1):
                if values[-1] == "Discarded candidate":
                    code, label = "FP", "False positive"
                else:
                    code, label = "H", "High"
                library.row_mark(case, index, row, code, label, "")
        yield client, library, case


def graph(client, case, **params):
    response = client.get(f"/api/cases/{case}/graph/correlations", params=params)
    assert response.is_success, response.text
    return response.json()


def test_observed_relationships_link_only_structured_fields(evidence):
    client, _, case = evidence
    result = graph(client, case)
    nodes = {node["id"]: node for node in result["nodes"]}
    edges = [edge for edge in result["edges"] if edge["confidence"] == "observed"]
    labels = {
        (
            edge["relation"],
            nodes[edge["source"]]["label"].casefold(),
            nodes[edge["target"]]["label"].casefold(),
        )
        for edge in edges
    }
    assert {
        ("host_account", "wk-01", "alice"),
        ("host_account", "wk-02", "alice"),
        ("host_source_ip", "wk-01", "192.0.2.10"),
        ("host_outbound_ip", "wk-01", "198.51.100.10"),
        ("host_remote_ip", "wk-01", "203.0.113.11"),
        ("host_inbound_ip", "wk-02", "203.0.113.12"),
        ("host_hash", "wk-01", DIGEST),
        ("host_indicator", "wk-01", "login.example.test"),
    } <= labels
    assert not any(node["label"] == "Unknown" and node["kind"] == "host" for node in nodes.values())
    assert not any(node["label"] == "invalid" and node["kind"] == "hash" for node in nodes.values())
    assert {node["label"] for node in nodes.values()}.isdisjoint(
        {"203.0.113.99", "unstructured.example.test"}
    )
    account_edges = [edge for edge in edges if edge["relation"] == "host_account"]
    assert sorted(edge["count"] for edge in account_edges) == [1, 2]
    assert len({edge["target"] for edge in account_edges}) == 2
    [remote] = [edge for edge in edges if edge["relation"] == "host_remote_ip"]
    assert "direction" in remote["explanation"].casefold()
    assert all(edge["records"] for edge in edges)


def test_explicit_process_identity_is_scoped_to_the_same_host(evidence):
    client, _, case = evidence
    result = graph(client, case)
    [process] = [edge for edge in result["edges"] if edge["relation"] == "same_process_id"]
    assert process["confidence"] == "observed"
    assert {row["description"] for row in process["records"]} == {"Connection", "Peer address"}
    assert {row["line"] for row in process["records"]} == {1, 2}
    assert len({row["record"] for row in process["records"]}) == 1
    nodes = {node["id"]: node for node in result["nodes"]}
    assert [row["description"] for row in nodes[process["source"]]["records"]] == ["Connection"]
    assert [row["description"] for row in nodes[process["target"]]["records"]] == ["Peer address"]


def test_time_links_require_dated_rows_on_the_same_host_inside_the_window(evidence):
    client, _, case = evidence
    result = graph(client, case, minutes=5)
    candidates = [edge for edge in result["edges"] if edge["confidence"] == "candidate"]
    assert [edge["relation"] for edge in candidates] == ["same_host_sequence"]
    assert [[row["description"] for row in edge["records"]] for edge in candidates] == [
        ["Connection", "Peer address"]
    ]
    assert result["minutes"] == 5
    assert all("time" in row and "machine" in row for row in candidates[0]["records"])


def test_false_positive_observations_are_excluded_unless_requested(evidence):
    client, _, case = evidence
    without = graph(client, case)
    with_fp = graph(client, case, include_false_positives=True)
    assert without["summary"]["observations"] == 7
    assert with_fp["summary"]["observations"] == 8
    assert "Discarded candidate" not in {node["label"] for node in without["nodes"]}
    assert "Discarded candidate" in {node["label"] for node in with_fp["nodes"]}


@pytest.mark.parametrize("sparse", (False, True))
def test_evidence_links_resolve_after_regrouping_the_case(evidence, monkeypatch, sparse):
    client, library, case = evidence
    before = graph(client, case)
    if sparse:
        monkeypatch.setattr(collection_organization, "MAX_COLUMNS", 1)
    library.reorganize(case, "combined")
    combined = library.case(case)["analyses"]
    assert any(item["source_info"].get("storage_format") for item in combined) == sparse
    after = graph(client, case)
    assert after == graph(client, case)
    assert {edge["id"] for edge in before["edges"]} == {edge["id"] for edge in after["edges"]}
    [process] = [edge for edge in after["edges"] if edge["relation"] == "same_process_id"]
    for row in process["records"]:
        proof = client.get(
            f"/api/cases/{case}/tracking/source",
            params={"record": row["record"], "line": row["line"]},
        )
        assert proof.is_success, proof.text
        result = proof.json()
        assert (row["analysis"], row["row"]) == (result["analysis"], result["row_id"])
        assert result["values"][result["columns"].index("Message")] == row["description"]


def test_closed_sources_keep_original_evidence(evidence):
    client, library, case = evidence
    index = next(
        item["index"] for item in library.case(case)["analyses"] if item["label"] == "alpha.csv"
    )
    library.close_analysis(case, index)
    [edge] = [
        item for item in graph(client, case)["edges"] if item["relation"] == "same_process_id"
    ]
    for row in edge["records"]:
        assert row["analysis"] is None
        proof = client.get(
            f"/api/cases/{case}/tracking/source",
            params={"record": row["record"], "line": row["line"]},
        )
        assert proof.is_success, proof.text
        record = proof.json()
        assert record["values"][record["columns"].index("Message")] == row["description"]


def test_portable_copy_rebinds_original_rows(evidence):
    client, library, case = evidence
    library.export_package(case)
    copied = library.import_package(library.package_file(case))["id"]
    [edge] = [
        item for item in graph(client, copied)["edges"] if item["relation"] == "same_process_id"
    ]
    for row in edge["records"]:
        proof = client.get(
            f"/api/cases/{copied}/tracking/source",
            params={"record": row["record"], "line": row["line"]},
        )
        assert proof.is_success, proof.text
        record = proof.json()
        assert (record["analysis"], record["row_id"]) == (row["analysis"], row["row"])
        assert record["values"][record["columns"].index("Message")] == row["description"]


def test_missing_original_is_an_observation_without_graph_evidence(evidence):
    client, library, case = evidence
    folder = library.library.folder(case)

    def remove_reference(data):
        event = next(
            event for event in data["evidence_events"] if event["description"] == "Peer address"
        )
        event["origin"]["record"] = "no-such-record.duckdb"

    ws.mutate(folder, remove_reference)
    result = graph(client, case)
    [node] = [item for item in result["nodes"] if item["label"] == "Peer address"]
    assert node["kind"] == "observation"
    assert "record" not in node["records"][0]
    assert not any(node["id"] in (edge["source"], edge["target"]) for edge in result["edges"])


def test_conflicting_source_fields_do_not_assign_host_or_traffic_direction(tmp_path):
    source = tmp_path / "conflicts.csv"
    source.write_text(
        "Host Name,Host_Name,SourceIP,DestinationIP,Direction,ConnectionDirection,Message\n"
        "WK-01,WK-02,192.0.2.10,192.0.2.11,inbound,inbound,Conflicting host names\n"
        "WK-03,wk-03,192.0.2.20,192.0.2.21,inbound,outbound,Conflicting directions\n",
        encoding="utf-8",
    )
    app = create_app(tmp_path / "cases")
    with TestClient(app) as client:
        library = app.state.library
        case = library.create_case("Conflicting fields", "", "windows")["id"]
        library.import_source(case, source, organization="files")
        for line in (1, 2):
            library.row_mark(case, 0, line, "H", "High", "")
        result = graph(client, case)
    assert [node["label"].casefold() for node in result["nodes"] if node["kind"] == "host"] == [
        "wk-03"
    ]
    assert {edge["relation"] for edge in result["edges"]} == {
        "recorded_host",
        "host_source_ip",
        "host_destination_ip",
    }


def test_graph_reports_capped_observations_and_evidence_samples(tmp_path):
    source = tmp_path / "observations.csv"
    begin = datetime(2026, 10, 12, 10, tzinfo=UTC)
    times = [(begin + timedelta(seconds=index)).isoformat() for index in range(241)]
    source.write_text(
        "Timestamp,Host\n" + "".join(f"{time},WK-01\n" for time in times), encoding="utf-8"
    )
    app = create_app(tmp_path / "cases")
    with TestClient(app) as client:
        library = app.state.library
        case = library.create_case("Bounded graph", "", "windows")["id"]
        library.import_source(case, source, organization="files")
        record = library._evidence_reference(case, library._case_for(case, 0), 1)["record"]
        events = [
            dict(
                event_fields({"description": f"Observation {line}", "time": time}),
                id=ws.identifier(),
                origin={"record": record, "line": line, "file": source.name},
            )
            for line, time in enumerate(times, 1)
        ]
        ws.mutate(library.library.folder(case), lambda data: data.update(evidence_events=events))
        result = graph(client, case)
        assert graph(client, case) == result
    assert result["summary"]["observations"] == 241
    assert result["summary"]["omitted"] == 1
    [host] = [node for node in result["nodes"] if node["kind"] == "host"]
    assert host["count"] == 240
    assert len(host["records"]) == 8
    assert "Observation 241" not in {node["label"] for node in result["nodes"]}


@pytest.mark.parametrize("value", (0, 4, 1441, "1.5"))
def test_invalid_correlation_windows_are_refused(evidence, value):
    client, _, case = evidence
    response = client.get(f"/api/cases/{case}/graph/correlations", params={"minutes": value})
    assert response.status_code == 422


def test_relationship_record_preserves_the_original_supporting_field_names(evidence):
    client, _, case = evidence
    result = graph(client, case)
    [edge] = [
        item
        for item in result["edges"]
        if item["relation"] == "host_account" and item["count"] == 2
    ]
    fields = edge["records"][0].get("fields", {})
    assert fields.get("Host") == "WK-01" and fields.get("Account") == "alice"
