import csv
import io
from datetime import UTC, datetime, timedelta

import duckdb
import pytest
from fastapi.testclient import TestClient

from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.server import create_app


@pytest.fixture
def api(tmp_path):
    root = tmp_path / "cases"
    case = InvestigationLibrary(root).create("Clock checks", display_timezone="America/New_York")
    with TestClient(create_app(root)) as client:
        yield client, f"/api/cases/{case['id']}"


def _ns(stamp):
    delta = stamp - datetime(1970, 1, 1, tzinfo=UTC)
    return (delta.days * 86400 + delta.seconds) * 10**9 + delta.microseconds * 1000


def test_timeline_window_export_and_dst_day_bounds_agree_to_a_nanosecond(api, tmp_path):
    client, route = api
    source = tmp_path / "occurrences.csv"
    source.write_text(
        "Timestamp,Description\n"
        "2024-11-03T01:15:00.000000001-04:00,First fold\n"
        "2024-11-03T01:15:00.000000002-04:00,Next instant\n"
        "2024-11-03T01:15:00.000000001-05:00,Second fold\n"
        "invalid,Undated\n",
        encoding="utf-8",
    )
    client.post(route + "/import", json={"source": str(source)}).raise_for_status()
    start = _ns(datetime(2024, 11, 3, 5, 15, tzinfo=UTC)) + 1
    end = start + 3600 * 10**9
    timeline = client.get(route + "/timeline").raise_for_status().json()
    assert [row[9] for row in timeline["rows"]] == [str(start), str(start + 1), str(end), None]
    assert timeline["extent"]["ns"] == timeline["window"]["ns"] == [str(start), str(end)]
    bounds = {"start": str(start + 1), "end": str(start + 1)}
    subset = client.get(route + "/timeline", params=bounds).raise_for_status().json()
    assert [row[1] for row in subset["rows"]] == [2]
    assert subset["window"]["ns"] == subset["extent"]["ns"] == list(bounds.values())
    exported = client.get(route + "/timeline/export", params=bounds).raise_for_status()
    [_, record] = list(csv.reader(io.StringIO(exported.content.decode("utf-8-sig"))))
    assert "Next instant" in str(record) and exported.headers["X-Fireblade-Written"] == "1"
    for day, utc_start, hours in (
        ("2024-11-03", datetime(2024, 11, 3, 4, tzinfo=UTC), 25),
        ("2024-03-10", datetime(2024, 3, 10, 5, tzinfo=UTC), 23),
    ):
        response = client.get(route + "/timeline/range", params={"start": day, "end": day})
        assert response.raise_for_status().json() == {
            "start": str(_ns(utc_start)),
            "end": str(_ns(utc_start + timedelta(hours=hours)) - 1),
        }


@pytest.mark.parametrize("endpoint", ["timeline", "timeline/export", "timeline/range"])
def test_reversed_timeline_range_reports_invalid_selection(api, tmp_path, endpoint):
    client, route = api
    source = tmp_path / "one.csv"
    source.write_text("Timestamp\n2026-01-01T00:00:00Z\n", encoding="utf-8")
    client.post(route + "/import", json={"source": str(source)}).raise_for_status()
    bounds = (
        {"start": "2026-01-02", "end": "2026-01-01"}
        if endpoint.endswith("range")
        else {"start": "1", "end": "0"}
    )
    assert client.get(route + "/" + endpoint, params=bounds).status_code == 400


def test_alert_neighborhood_excludes_one_nanosecond_outside_each_boundary(api, tmp_path):
    from fireblade.core.collection import Collection, ToolPack

    client, route = api
    library = client.app.state.library
    identifier = route.rsplit("/", 1)[1]
    evidence = tmp_path / "source.evtx"
    evidence.write_bytes(b"synthetic event source")
    output = library.library.folder(identifier) / "collections" / "test-clock"
    (output / "analyses").mkdir(parents=True)
    (output / "results").mkdir()
    collection = Collection(evidence, output, ToolPack(tmp_path / "tools"))
    events = output / "results" / "events.csv"
    events.write_text(
        "EventRecordId,TimeCreated,Computer,EventId\n"
        "1,2024-01-01T10:01:00.000000002Z,LAB,5\n"
        "2,2024-01-01T11:00:00.000000002+01:00,LAB,6\n"
        "3,2024-01-01T10:00:00.000000001Z,LAB,7\n"
        "4,2024-01-01T10:02:00.000000002Z,LAB,8\n"
        "5,2024-01-01T10:02:00.000000003Z,LAB,9\n",
        encoding="utf-8",
    )
    event_db = collection.import_result(events, "EvtxECmd")
    collection.report["files"].append(
        dict(
            path=str(evidence),
            runs=[dict(tool="EvtxECmd", outputs=[dict(analysis=event_db)])],
        )
    )
    alerts = output / "results" / "alerts.csv"
    alerts.write_text(
        "RuleTitle,RecordID,Timestamp,EventID,Computer,Fireblade_EVTX_Source\n"
        f"Observation,1,2024-01-01T10:01:00.000000002Z,5,LAB,{evidence}\n",
        encoding="utf-8",
    )
    collection.import_result(alerts, "Hayabusa")
    collection.save()
    library._publish_import(identifier, output)
    result = client.post(route + "/analyses/1/rows/1/context", params={"minutes": 1})
    summary = result.raise_for_status().json()
    assert summary["events"] == 3 and summary["references"] == 1
    assert summary["timestamp"] == "2024-01-01T10:01:00.000000002+00:00"
    with duckdb.connect(summary["recorded_path"], read_only=True) as db:
        assert db.execute("SELECT c1 FROM events ORDER BY __row_id").fetchall() == [
            ("2024-01-01T11:00:00.000000002+01:00",),
            ("2024-01-01T10:01:00.000000002Z",),
            ("2024-01-01T10:02:00.000000002Z",),
        ]
