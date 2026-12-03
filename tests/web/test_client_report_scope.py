"""Client communication contains attributed findings and explicitly scoped investigation work."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from lxml import html

from fireblade.core.case_workspace import empty
from fireblade.web import client_documents, tracking


def observation(number, description, verdict="confirmed", **origin):
    return {
        **tracking.event_fields(
            dict(
                description=description,
                verdict=verdict,
                machine="Training host",
                time=f"2026-11-02T10:{number:02}:00Z",
            )
        ),
        "id": f"{number:032x}",
        "origin": dict(
            {
                "record": "analyses/sample.timeline",
                "line": number,
                "file": r"C:\private\capture\Security.evtx",
                "artifact": "EVTX",
            },
            **origin,
        ),
    }


def exercise():
    data = empty()
    data["incident_context"] = {"objectives": "Check the account activity."}
    first = observation(1, "The reviewed account logged on.")
    twin = observation(2, first["description"], line=1)
    pending = observation(3, "Private unreviewed content", "open")
    rejected = observation(4, "Discarded private payload", "false_positive")
    lost = observation(5, "Ambiguous private payload", record_resolution="ambiguous")
    automatic = observation(6, "Raw rule title", artifact="Hayabusa", file="alerts.csv")
    events = [pending, rejected, lost, automatic, twin, first]
    data["evidence_events"] = events
    data["hypotheses"] = [
        {
            "question": "Did the recorded logon occur?",
            "verdict": "supported",
            "notes": "",
            "links": [{"event": twin["id"], "stance": "supports"}],
        },
        {
            "question": "Open private theory",
            "verdict": "open",
            "notes": "",
            "links": [{"event": first["id"], "stance": "supports"}],
        },
        {
            "question": "Mixed private theory",
            "verdict": "refuted",
            "notes": "",
            "links": [
                {"event": first["id"], "stance": "contradicts"},
                {"event": pending["id"], "stance": "supports"},
            ],
        },
    ]
    data["actions"] = [
        {"title": "Revoke training token", "status": "done", "type": "remediation", "owner": "us"},
        {
            "title": "Review remaining tokens",
            "status": "todo",
            "type": "remediation",
            "owner": "client",
        },
        {"title": "Internal lab meeting", "status": "done", "type": "meeting", "owner": "us"},
        {
            "title": "Abandoned remediation",
            "status": "cancelled",
            "type": "remediation",
            "owner": "client",
        },
    ]
    data["iocs"] = [
        {"value": "192.0.2.10", "kind": "ip", "status": "confirmed", "label": "Reviewed address"},
        {"value": "192.0.2.11", "kind": "ip", "status": "new"},
        {"value": "192.0.2.12", "kind": "ip", "status": "benign"},
    ]
    return data, events


def select(*args, **kwargs):
    from fireblade.web import client_report_scope

    return client_report_scope.select(*args, **kwargs)


def test_policy_explains_every_exclusion_and_keeps_citation_aliases_without_mutation():
    data, events = exercise()
    before = deepcopy(data)
    chosen = select(data, events, [{"file": "/private/input/Security.evtx"}], documents=[object()])
    scope = chosen["scope"]
    assert {
        k: scope[k]
        for k in (
            "confirmed",
            "open_excluded",
            "false_positive_excluded",
            "duplicate_excluded",
            "unsourced_excluded",
            "detector_only_excluded",
            "inventory_count",
            "analyses",
        )
    } == {
        "confirmed": 1,
        "open_excluded": 1,
        "false_positive_excluded": 1,
        "duplicate_excluded": 1,
        "unsourced_excluded": 1,
        "detector_only_excluded": 1,
        "inventory_count": 1,
        "analyses": 1,
    }
    assert [r["text"] for r in chosen["observations"]] == ["The reviewed account logged on."]
    assert chosen["observations"][0]["source"] == "Security.evtx"
    assert chosen["hypotheses"][0]["citations"] == [("supports", 1)]
    assert scope["hypotheses_included"] == 1 and scope["hypotheses_excluded"] == 2
    assert [r["title"] for r in chosen["completed"]] == ["Revoke training token"]
    assert [r["title"] for r in chosen["next_steps"]] == ["Review remaining tokens"]
    assert (scope["actions_included"], scope["actions_excluded"], scope["recommendations"]) == (
        2,
        2,
        1,
    )
    assert (scope["indicators_included"], scope["indicators_excluded"]) == (1, 2)
    assert not scope["detector_summary_included"] and scope["detector_groups"] is None
    assert set(scope["rationale"]) == {
        "observations",
        "hypotheses",
        "actions",
        "indicators",
        "inventory",
        "detectors",
        "impact",
    }
    assert data == before


def test_chronological_selection_is_bounded_and_distinguishes_identically_named_evidence():
    data = empty()
    events = [
        observation(1, f"Observed record {n}", record=f"analyses/source-{n}.timeline", line=n)
        | {"id": f"{n:032x}"}
        for n in range(1, 150)
    ]
    chosen = select(data, reversed(events), [], language="fr")
    observed = chosen["observations"]
    assert len(observed) == 50 and chosen["scope"]["observations_omitted"] == 99
    assert len({r["source_number"] for r in observed}) == 50
    assert observed[0]["text"] == "Observed record 1"
    assert "observations" in chosen["scope"]["rationale"]["observations"].lower()


@pytest.mark.parametrize(
    "language,empty_impact",
    [
        ("en", "Business impact has not been established"),
        ("fr", "L’impact métier n’a pas été établi"),
    ],
)
def test_mixed_client_report_does_not_copy_technical_or_unreviewed_content(language, empty_impact):
    data, events = exercise()
    sources = [{"file": "/private/raw/hostdump.txt", "kind": "raw"}]
    alerts = [
        SimpleNamespace(
            count=4,
            title="Raw rule title",
            tactics="Private tactic mapping",
            techniques="T9999",
            host="Detector host",
            samples=[99],
            source="/private/alerts",
            rule_id="Private rule ID",
            level="high",
        )
    ]
    result = client_documents.report(
        "Training case", data, events, sources, language=language, findings=alerts
    )
    tree = html.document_fromstring(result)
    text = tree.find("body").text_content()
    for omitted in (
        "Private unreviewed content",
        "Discarded private payload",
        "Ambiguous private payload",
        "Raw rule title",
        "Private tactic mapping",
        "T9999",
        "Open private theory",
        "Mixed private theory",
        "Internal lab meeting",
        "Abandoned remediation",
        "hostdump.txt",
        "private",
        "192.0.2.11",
        "192.0.2.12",
    ):
        assert omitted not in text
    assert text.count("The reviewed account logged on.") == 1
    assert empty_impact in text and "Security.evtx" in text
    assert all(
        value in text
        for value in (
            "192.0.2.10",
            "Revoke training token",
            "Review remaining tokens",
            "Did the recorded logon occur?",
            "Check the account activity.",
        )
    )
    assert not tree.xpath("//h2[contains(., 'MITRE')]|//h3[contains(., 'MITRE')]")


def test_selected_detector_counts_have_no_rule_metadata_and_sparse_report_is_readable():
    scope = select(empty(), [], [], findings=[SimpleNamespace(count=4), SimpleNamespace(count=2)])[
        "scope"
    ]
    assert scope["detector_summary_included"] and (
        scope["detector_groups"],
        scope["detector_hits"],
    ) == (2, 6)
    sparse = html.document_fromstring(
        client_documents.report("Training case", empty(), [], [], language="en")
    )
    text = sparse.find("body").text_content()
    assert "No confirmed observations with a source row" in text
    assert "Not found" not in text
    assert not any(
        word in text
        for word in ("Offensive tool analysis", "Dynamic analysis", "MITRE", "Detection rule")
    )
    assert len(sparse.xpath("//h2|//h3|//h4")) < 12


def test_report_discloses_when_eligible_material_is_abbreviated():
    data = empty()
    event = observation(1, "The listed record was reviewed.")
    data["iocs"] = [
        {"kind": "ip", "status": "confirmed", "value": f"192.0.2.{i}"} for i in range(1, 28)
    ]
    data["actions"] = [
        {"title": f"Client task {i}", "status": "todo", "owner": "client", "type": "remediation"}
        for i in range(31)
    ]
    data["hypotheses"] = [
        {
            "question": f"Theory {i}",
            "verdict": "refuted",
            "links": [{"event": event["id"], "stance": "contradicts"}],
        }
        for i in range(13)
    ]
    receipts = [{"name": f"Training-{i}.zip"} for i in range(21)]
    result = select(data, [event], [], archives=receipts)
    assert result["omitted"] == {
        "archives": 1,
        "indicators": 2,
        "hypotheses": 1,
        "completed": 0,
        "next_steps": 1,
    }
    rendered = (
        html.document_fromstring(
            client_documents.report(
                "Training",
                data,
                [event],
                [],
                language="en",
                case_information={"archives": receipts},
            )
        )
        .find("body")
        .text_content()
    )
    assert "2 more confirmed indicators" in rendered
    assert "1 more archive receipt" in rendered


def test_normal_client_preview_and_export_return_the_same_scope(tmp_path):
    from fastapi.testclient import TestClient

    from fireblade.web.server import create_app

    source = tmp_path / "source.csv"
    source.write_text(
        "Hostname,Observation\nDEMO,Reviewed entry\nDEMO,Private candidate\nDEMO,Excluded test\n"
    )
    with TestClient(create_app(tmp_path / "cases")) as client:
        case = (
            client.post("/api/cases", json={"name": "Sourced review"})
            .raise_for_status()
            .json()["id"]
        )
        root = f"/api/cases/{case}"
        client.post(
            root + "/import", json={"source": str(source), "organization": "files"}
        ).raise_for_status()
        for row, verdict, description in [
            (1, "confirmed", "An approved observation"),
            (2, "open", "Internal candidate draft"),
            (3, "false_positive", "Internal rejection"),
        ]:
            client.post(
                root + "/tracking/events",
                json={"analysis": 0, "row": row, "description": description, "verdict": verdict},
            ).raise_for_status()
        initial = (
            client.post(root + "/client-report", json={"preview": True}).raise_for_status().json()
        )
        assert initial["scope"]["confirmed"] == 1 and initial["scope"]["open_excluded"] == 1
        assert initial["scope"]["false_positive_excluded"] == 1
        assert (
            initial["scope"]["detector_groups"] is None
            and not initial["scope"]["detector_summary_included"]
        )
        assert initial["html"].count("An approved observation") == 1
        assert (
            "Internal candidate draft" not in initial["html"]
            and str(tmp_path) not in initial["html"]
        )
        chosen = (
            client.post(root + "/client-report", json={"preview": True, "findings": True})
            .raise_for_status()
            .json()
        )
        assert (
            chosen["scope"]["detector_groups"] == 0 and chosen["scope"]["detector_summary_included"]
        )
        assert "Machine-generated, unvalidated" in chosen["html"]
        result = (
            client.post(
                root + "/client-report",
                json={"preview_token": initial["preview_token"], "format": "html"},
            )
            .raise_for_status()
            .json()
        )
        assert result["scope"] == initial["scope"]


def test_selection_prefers_analyst_interest_then_confidence_and_displays_selection_in_time_order():
    events = [
        observation(1, f"Reviewed entry {i}", line=i) | {"id": f"{i:032x}"} for i in range(1, 55)
    ]
    events[-1].update(level="critical", time="2026-11-10T08:00:00Z")
    events[-2].update(confidence="confirmed", time="2026-11-08T08:00:00Z")
    chosen = select(empty(), events, [])
    assert [row["line"] for row in chosen["observations"]] == [*range(1, 49), 53, 54]
    assert chosen["scope"]["observations_omitted"] == 4


def test_sparse_report_identifies_missing_assessment_and_prints_cover_before_content():
    doc = html.document_fromstring(
        client_documents.report(
            "Review",
            empty(),
            [],
            [],
            language="en",
            coverage={"findings": [{"severity": "warning", "path": "/private/extraction"}]},
        )
    )
    assert "No analyst assessment has been recorded" in doc.find("body").text_content()
    assert doc.xpath("//section[@class='cover']/following-sibling::*[1][@class='page-break']")
    assert doc.xpath("//h3[text()='Collection coverage']")
    assert "/private/" not in doc.text_content()


@pytest.mark.parametrize(
    "headers",
    [
        "Timestamp,Computer,Level,RuleTitle",
        "Timestamp,Computer,Level,Chainsaw rule",
        "timestamp,path,Event ID,Record ID,Computer,detections",
    ],
)
def test_client_preview_excludes_confirmed_detector_rows_by_registered_schema_even_when_closed(
    tmp_path, headers
):
    from fastapi.testclient import TestClient

    from fireblade.web.server import create_app

    source = tmp_path / "records.csv"
    source.write_text(headers + "\n" + ",".join(["value"] * len(headers.split(","))) + "\n")
    other = tmp_path / "inventory.csv"
    other.write_text("Hostname,Status\nDEMO,Recorded\n")
    with TestClient(create_app(tmp_path / "cases")) as http:
        case = http.post("/api/cases", json={"name": "Schema review"}).raise_for_status().json()
        base = f"/api/cases/{case['id']}"
        for item in (source, other):
            http.post(
                base + "/import", json={"source": str(item), "organization": "files"}
            ).raise_for_status()
        http.post(
            base + "/tracking/events",
            json={
                "analysis": 0,
                "row": 1,
                "verdict": "confirmed",
                "description": "Unvalidated detector label",
            },
        ).raise_for_status()
        for closed in [False, True]:
            if closed:
                http.delete(base + "/analyses/0").raise_for_status()
            preview = (
                http.post(base + "/client-report", json={"preview": True}).raise_for_status().json()
            )
            assert preview["scope"]["detector_only_excluded"] == 1
            assert preview["scope"]["confirmed"] == 0
            assert "Unvalidated detector label" not in preview["html"]


def test_original_event_log_named_after_a_detector_can_still_be_cited():
    record = observation(1, "Reviewed original", file="Hayabusa-Security.evtx", artifact="EVTX")
    assert select(empty(), [record], [])["scope"]["confirmed"] == 1
