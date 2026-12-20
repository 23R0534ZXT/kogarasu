"""New 0.18.1 journeys joining report snapshots to the working investigation."""

from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from lxml import html

from fireblade.web.server import create_app


@pytest.fixture()
def reviewed_case(tmp_path):
    root = tmp_path / "cases"
    source = tmp_path / "review.csv"
    source.write_text(
        "Timestamp,Host,Message\n"
        "2026-12-19T10:00:00Z,WKS-ALPHA,First source record\n"
        "2026-12-19T10:01:00Z,WKS-BETA,Second source record\n"
        "2026-12-19T10:02:00Z,WKS-GAMMA,Third source record\n",
        encoding="utf-8",
    )
    with TestClient(create_app(root)) as client:
        case = client.post("/api/cases", json={"name": "0181 report handoff"}).json()["id"]
        base = f"/api/cases/{case}"
        client.post(
            base + "/import", json={"source": str(source), "organization": "files"}
        ).raise_for_status()
        events = []
        for row, verdict, description in (
            (1, "confirmed", "Verified WKS-ALPHA activity"),
            (2, "false_positive", "Rejected WKS-BETA lead"),
            (3, "open", "Unresolved WKS-GAMMA lead"),
        ):
            events.append(
                client.post(
                    base + "/tracking/events",
                    json={
                        "analysis": 0,
                        "row": row,
                        "verdict": verdict,
                        "description": description,
                    },
                )
                .raise_for_status()
                .json()
            )
        yield client, root, base, events, source


def _body(markup):
    return html.document_fromstring(markup).find("body").text_content()


def test_reviewed_french_draft_keeps_its_scope_after_verdict_change_and_portable_delivery(
    reviewed_case,
):
    """Regenerating at create/export time would silently replace the reviewed evidence."""
    client, root, base, events, source = reviewed_case
    original = source.read_bytes()
    client.put(base + "/incident-context", json={"objectives": "Review the original logon"})
    action = (
        client.post(
            base + "/actions",
            json={
                "title": "Rotate WKS-ALPHA credentials",
                "owner": "client",
                "type": "remediation",
                "observation": events[0]["id"],
            },
        )
        .raise_for_status()
        .json()
    )
    client.post(
        base + "/actions", json={"title": "Internal peer review", "type": "meeting"}
    ).raise_for_status()
    french = (
        client.post(
            base + "/client-report",
            json={
                "preview": True,
                "language": "fr",
                "title": "Rapport WKS-ALPHA",
                "findings": True,
            },
        )
        .raise_for_status()
        .json()
    )
    assert french["scope"]["confirmed"] == 1
    assert french["scope"]["actions_included"] == 1
    assert french["scope"]["false_positive_excluded"] == 1
    assert french["scope"]["open_excluded"] == 1
    assert french["scope"]["detector_summary_included"] is True
    assert html.document_fromstring(french["html"]).get("lang") == "fr"

    for event, verdict in ((events[0], "false_positive"), (events[1], "confirmed")):
        client.post(
            base + "/tracking/events", json={**event, "verdict": verdict}
        ).raise_for_status()
    client.patch(base + "/actions/" + action["id"], json={"status": "cancelled"}).raise_for_status()
    client.put(
        base + "/incident-context", json={"objectives": "Review the later lead"}
    ).raise_for_status()
    current = (
        client.post(
            base + "/client-report",
            json={"preview": True, "language": "en", "title": "Current lead"},
        )
        .raise_for_status()
        .json()
    )
    assert current["scope"]["confirmed"] == 1
    assert current["scope"]["actions_included"] == 0
    assert current["scope"]["actions_excluded"] == 2
    assert current["scope"]["detector_summary_included"] is False
    assert "Rejected WKS-BETA lead" in _body(current["html"])
    assert "Verified WKS-ALPHA activity" not in _body(current["html"])
    assert "Rotate WKS-ALPHA credentials" not in _body(current["html"])

    draft = (
        client.post(base + "/report-drafts", json={"preview_token": french["preview_token"]})
        .raise_for_status()
        .json()
    )
    path = base + "/report-drafts/" + draft["id"]
    assert draft["language"] == "fr"
    assert draft["scope"]["actions_included"] == 1
    assert "Review the original logon" in _body(draft["html"])
    assert "Review the later lead" not in _body(draft["html"])
    assert "Verified WKS-ALPHA activity" in _body(draft["html"])
    assert "Rejected WKS-BETA lead" not in _body(draft["html"])
    assert (
        client.post(
            base + "/report-drafts", json={"preview_token": french["preview_token"]}
        ).status_code
        == 400
    )
    saved = (
        client.put(
            path,
            json={
                "revision": 1,
                "title": "Rapport WKS-ALPHA",
                "body": draft["body"]
                + "<h2>Passation</h2><p>WKS-ALPHA reviewed by a second analyst.</p>",
            },
        )
        .raise_for_status()
        .json()
    )
    assert saved["revision"] == 2
    options = {"revision": 2, "redactions": [{"value": "WKS-ALPHA", "replacement": "Poste A"}]}
    delivery = (
        client.post(path + "/export", json={**options, "format": "html"}).raise_for_status().json()
    )
    delivered = client.get(delivery["url"]).raise_for_status().text
    assert "Poste A reviewed by a second analyst." in _body(delivered)
    assert "WKS-ALPHA" not in delivered
    assert "WKS-ALPHA reviewed by a second analyst." in client.get(path).json()["body"]
    package = client.post(base + "/package").raise_for_status().json()
    archive = client.get(package["url"]).raise_for_status().content
    copied = (
        client.post("/api/cases/import-package", files={"file": ("handoff.fireblade", archive)})
        .raise_for_status()
        .json()["id"]
    )
    assert source.read_bytes() == original

    with TestClient(create_app(root)) as restarted:
        copied_path = f"/api/cases/{copied}/report-drafts/{draft['id']}"
        reopened = restarted.get(copied_path).raise_for_status().json()
        assert reopened["revision"] == 2 and reopened["language"] == "fr"
        assert reopened["scope"]["actions_included"] == 1
        assert reopened["scope"]["detector_summary_included"] is True
        assert "Verified WKS-ALPHA activity" in _body(reopened["html"])
        assert "WKS-ALPHA reviewed by a second analyst." in reopened["body"]
        masked = (
            restarted.post(copied_path + "/export", json={**options, "preview": True})
            .raise_for_status()
            .json()
        )
        assert masked["title"] == "Rapport Poste A"
        assert "WKS-ALPHA" not in masked["html"]


def test_rejected_observation_keeps_action_graph_and_checklist_evidence_after_handoff(
    reviewed_case,
):
    """A verdict change must change client scope without severing the investigation trail."""
    client, root, base, events, source = reviewed_case
    original = source.read_bytes()
    action = (
        client.post(
            base + "/actions",
            json={
                "title": "Document the exclusion",
                "owner": "client",
                "observation": events[0]["id"],
            },
        )
        .raise_for_status()
        .json()
    )
    reference = client.get(base + "/timeline/row/0/1").raise_for_status().json()["reference"]
    diagrams = base + "/graph/diagrams"
    graph = (
        client.post(
            diagrams,
            json={
                "name": "Reviewed relation",
                "nodes": [
                    {"id": "1" * 32, "label": "WKS-ALPHA", "x": 20, "y": 30, "reference": reference}
                ],
                "edges": [],
            },
        )
        .raise_for_status()
        .json()
    )
    changed = deepcopy(graph)
    changed["nodes"][0].update(
        label="Excluded workstation", details="Retained to explain the rejection"
    )
    updated = client.post(diagrams, json=changed).raise_for_status().json()
    assert client.post(diagrams, json=graph).status_code == 409
    client.patch(
        base + "/checklist/windows-logons",
        json={
            "status": "reviewed",
            "note": "Source row 1 was excluded after peer review",
            "follow_up": True,
        },
    ).raise_for_status()
    client.post(
        base + "/tracking/events", json={**events[0], "verdict": "false_positive"}
    ).raise_for_status()
    client.patch(base + "/actions/" + action["id"], json={"status": "done"}).raise_for_status()
    snapshot = (
        client.post(base + "/client-report", json={"preview": True}).raise_for_status().json()
    )
    assert snapshot["scope"]["confirmed"] == 0
    assert snapshot["scope"]["false_positive_excluded"] == 2
    assert "Verified WKS-ALPHA activity" not in _body(snapshot["html"])
    assert "Document the exclusion" in _body(snapshot["html"])
    package = client.post(base + "/package").raise_for_status().json()
    archive = client.get(package["url"]).raise_for_status().content
    copied = (
        client.post("/api/cases/import-package", files={"file": ("reviewed.fireblade", archive)})
        .raise_for_status()
        .json()["id"]
    )

    with TestClient(create_app(root)) as restarted:
        copied_base = f"/api/cases/{copied}"
        stored = restarted.get(copied_base + "/workspace").raise_for_status().json()
        linked = next(
            item for item in stored["actions"] if item["title"] == "Document the exclusion"
        )
        assert linked["observation"] == events[0]["id"] and linked["status"] == "done"
        observation = restarted.get(
            copied_base + "/tracking/events/" + linked["observation"]
        ).json()
        assert observation["verdict"] == "false_positive"
        [diagram] = (
            restarted.get(copied_base + "/graph/diagrams").raise_for_status().json()["graphs"]
        )
        assert diagram["revision"] == updated["revision"]
        assert diagram["nodes"][0]["label"] == "Excluded workstation"
        proof = restarted.get(
            copied_base + "/tracking/source", params=diagram["nodes"][0]["reference"]
        )
        assert proof.raise_for_status().json()["reference"]["line"] == 1
        assert "WKS-ALPHA" in proof.json()["values"]
        assert "First source record" in proof.json()["values"]
        review = next(item for item in stored["checklist"] if item["id"] == "windows-logons")
        assert (review["status"], review["note"], review["follow_up"]) == (
            "reviewed",
            "Source row 1 was excluded after peer review",
            True,
        )
    assert source.read_bytes() == original
