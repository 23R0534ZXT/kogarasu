from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from fireblade.core.client_report import build, write
from fireblade.core.engine import Case
from fireblade.core.findings import Group
from fireblade.core.models import AnalysisSnapshot, View


def group(title="Encoded PowerShell", host="SRV01", level="critical", start=None):
    return Group(
        key=title,
        title=title,
        level=level,
        host=host,
        channel="PowerShell",
        event_ids=("4104",),
        tactics="Execution",
        techniques="T1059.001 PowerShell",
        rule_id="r",
        rule_file="f",
        start=start or datetime(2026, 11, 10, 8, tzinfo=UTC),
        end=start or datetime(2026, 11, 10, 8, 3, tzinfo=UTC),
        count=12,
        details="powershell -enc ...",
    )


def workspace():
    return dict(
        client=dict(name="ACME", reference="REF-2026-7", sector="Industrie", contact="M. Client"),
        engagement=dict(
            contract="CT-9",
            lead="M. Martin",
            start="2026-11-01",
            end="2026-11-20",
            notes="Périmètre : siège et deux serveurs.",
        ),
        entities=[
            dict(
                kind="machine",
                label="SRV01",
                hostname="SRV01",
                ip="10.0.0.5",
                os="Windows Server 2022",
                tags=["critique"],
            )
        ],
        actions=[
            dict(
                title="Réinitialiser les comptes",
                machine="SRV01",
                owner="client",
                status="waiting_client",
                priority="high",
                due="2026-11-25",
                reference="JIRA-1",
            ),
            dict(
                title="Clore l'accès distant",
                machine="SRV01",
                owner="us",
                status="done",
                priority="medium",
                due=None,
                reference="",
            ),
        ],
        iocs=[
            dict(
                kind="domain",
                value="exemple.fr",
                status="confirmed",
                machine="SRV01",
                label="C2 suspecté",
                source="analyse DNS",
            )
        ],
        graph=dict(nodes=[], edges=[]),
        destruction=[],
    )


def analysis(name, source, headers, rows):
    return SimpleNamespace(
        path="/case/" + name,
        source_info=dict(path=source, sha256="ab" * 32, rows=rows, headers=headers),
    )


def test_the_client_report_keeps_attributed_case_evidence_and_decisions():
    data = workspace()
    for status in ("new", "unknown", "benign", "", None):
        data["iocs"].append(dict(status=status, value=f"excluded-{status}.test"))
    source = analysis("lab.timeline", r"C:\capture\Security.evtx", ["EventID"], 25)
    alert = group(host="DETECTOR-ONLY-HOST")
    incident = SimpleNamespace(groups=[alert], hits=12, start=alert.start, end=alert.end)
    document = build(
        title="Rapport d'investigation",
        case_name="Affaire ACME",
        case_id="a" * 32,
        workspace=data,
        documents=[source],
        findings=[alert],
        incidents=[incident],
        analyst="Maxime",
        graph_png="INFERRED_GRAPH_PAYLOAD",
    )
    page = document["html"]
    for retained in (
        "ACME",
        "Affaire ACME",
        "a" * 32,
        "REF-2026-7",
        "CT-9",
        "Maxime",
        "SRV01",
        "Security.evtx",
        "lab.timeline",
        "ab" * 32,
        ">25<",
        "Réinitialiser les comptes",
        "En attente du client",
        "Clore l&#x27;accès distant",
        "exemple.fr",
        "analyse DNS",
        "Indicateurs confirmés",
        "Méthode et limites",
    ):
        assert retained in page
    for private in (
        alert.title,
        alert.host,
        alert.techniques,
        alert.tactics,
        alert.details,
        "en 1 constat",
        "MITRE",
        "Constats détaillés",
        "Chronologie des constats",
        "Constats les plus graves",
        "Graphe d'attaque",
        "INFERRED_GRAPH_PAYLOAD",
        "excluded-",
        "Détections automatiques non validées",
    ):
        assert private not in page
    assert document["iocs"] == 1
    assert document["open_actions"] == 1


def test_detector_counts_are_opt_in_attributed_and_independent_of_ui_findings():
    def raw_groups():
        raise AssertionError("A client report must not read raw detector results.")
        yield

    headers = ["Timestamp", "RuleTitle", "Level", "Computer"]
    first = analysis("first.timeline", r"C:\private\win.csv", headers, 27)
    second = analysis("second.timeline", "/private/macos.csv", headers, 0)
    unknown = analysis("old.timeline", "/private/old.csv", headers, None)
    unrelated = analysis("events.timeline", "/private/hayabusa-named.csv", ["EventID"], 409)
    options = dict(
        title="Volume d’alertes",
        documents=(first, second, unknown, unrelated),
        findings=raw_groups(),
        incidents=raw_groups(),
        graph_png="INFERRED_GRAPH_PAYLOAD",
    )
    assert "Détections automatiques non validées" not in build(**options)["html"]
    page = build(**options, include_detector_counts=True)["html"]
    summary = page.split("<h3>Détections automatiques non validées</h3>")[1].split("<h2>")[0]
    assert "win.csv" in summary and "first.timeline" in summary and ">27<" in summary
    assert "macos.csv" in summary and ">0<" in summary
    assert "old.csv" in summary and "indisponible" in summary
    assert "hayabusa-named.csv" not in summary and ">409<" not in summary
    assert "INFERRED_GRAPH_PAYLOAD" not in page and "private" not in page
    assert "impact" in summary


def test_missing_detector_sources_do_not_claim_zero_alerts():
    page = build(title="Rapport", include_detector_counts=True)["html"]
    assert "Aucun export au format Hayabusa" in page
    assert "0 alerte" not in page


def test_the_report_escapes_client_text_and_still_writes_a_file(tmp_path):
    data = workspace()
    data["client"]["name"] = "ACME <script>alert(1)</script>"
    data["actions"][0]["title"] = '" onmouseover="alert(2)'
    document = build(title="Rapport", workspace=data, findings=[], incidents=[])
    assert "<script>alert(1)</script>" not in document["html"]
    assert "&lt;script&gt;" in document["html"]
    target = tmp_path / "rapport.html"
    write(target, document)
    assert "ACME" in target.read_text(encoding="utf-8")


def test_an_empty_case_still_produces_a_report_that_says_what_is_missing():
    document = build(title="Rapport", workspace={}, findings=[], incidents=[])
    html = document["html"]
    assert "Aucune analyse ouverte" in html
    assert "Aucune action n'est consignée" in html
    assert "Aucun indicateur" in html
    assert "Aucune destruction" in html


def test_the_pdf_uses_real_import_counts_and_only_confirmed_indicators(tmp_path):
    source = tmp_path / "alerts.csv"
    source.write_text(
        "Timestamp,RuleTitle,Level,Computer\n"
        "2026-11-10,Detector-only label,high,Private-D1\n"
        "2026-11-11,Another detector label,low,Private-D2\n"
    )
    case = Case(tmp_path / "lab.timeline")
    try:
        case.import_csv(source)
        snapshot = AnalysisSnapshot(str(case.path), case.info, View(), b"")
    finally:
        case.close()

    data = workspace()
    data["iocs"].append(dict(status="new", value="unreviewed.test"))
    document = build(
        title="Rapport de contrôle",
        workspace=data,
        documents=[snapshot],
        include_detector_counts=True,
        findings=[group()],
    )
    target = tmp_path / "rapport.pdf"
    write(target, document, pdf=True)
    assert target.read_bytes().startswith(b"%PDF-")
    pypdf = pytest.importorskip("pypdf")
    words = " ".join(page.extract_text() for page in pypdf.PdfReader(target).pages).split()
    content = " ".join(words)
    assert "Détections automatiques non validées" in content
    assert "alerts.csv lab.timeline 2" in content
    assert "exemple.fr" in content and "ACME" in content
    for private in ("unreviewed.test", "Detector-only", "Private-D1", group().title):
        assert private not in content


def test_collection_coverage_is_attributed_to_the_recorded_check():
    page = build(
        title="Dossier",
        generated="2026-11-11T11:00:00Z",
        coverage={"created": "2026-11-06T09:00:00Z", "scope": "Contrôle initial", "findings": []},
    )["html"]
    assert "2026-11-06 09:00 UTC" in page and "Contrôle initial" in page
    assert "Aucun écart de couverture signalé au moment de la génération" not in page
