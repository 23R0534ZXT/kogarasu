"""Standalone, escaped reports from explicit forensic findings."""

import base64
import html
import json
import os
import tempfile
from bisect import bisect_right
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from fireblade.core.collection_annotations import source_ranges
from fireblade.core.models import OPERATORS, FilterGroup, View
from fireblade.core.paths import evidence_name, protected_destination
from fireblade.core.sparse_union import FORMAT, fields_from_record, record_columns
from fireblade.core.workspace_reader import WorkspaceReader


class ReportParts(list):
    def __init__(self):
        super().__init__()
        self.characters = 0

    def append(self, value):
        self.characters += len(value)
        if self.characters > 16 * 1024 * 1024:
            raise ValueError(
                "Rapport trop volumineux ; réduisez le nombre de constats ou de colonnes (16 millions de caractères maximum)"
            )
        super().append(value)


def describe_view(view, headers, *, language="fr"):
    from fireblade.core.i18n import lookup

    def tr(fr, en):
        return en if language == "en" else fr

    operators = {code: tr(label, lookup(label)) for label, code in OPERATORS}

    def condition(item):
        if isinstance(item, FilterGroup):
            values = [condition(child) for child in item.children]
            if item.logic == "not":
                return tr("NON (", "NOT (") + " ; ".join(values) + ")"
            return (
                "("
                + (tr(" ET ", " AND ") if item.logic == "and" else tr(" OU ", " OR ")).join(values)
                + ")"
            )
        name = (
            headers[item.column]
            if 0 <= item.column < len(headers)
            else {
                -1: tr("Ligne source", "Source row"),
                -2: tr("Signet", "Bookmark"),
                -3: "Note",
            }.get(item.column, tr("Colonne ", "Column ") + str(item.column))
        )
        return name + " " + operators.get(item.operator, item.operator) + " " + item.value

    parts = [tr("Recherche : ", "Search: ") + view.search] if view.search else []
    parts += [condition(item) for item in view.filters]
    if view.expression is not None:
        parts.append(condition(view.expression))
    if view.bookmarks_only:
        parts.append(tr("Signets uniquement", "Bookmarked rows only"))
    return "\n".join(parts) or tr("Aucun filtre", "No filter")


def _read_receipt(path):
    try:
        if path.stat().st_size <= 32 * 1024**2:
            return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return {}


def _original_ranges(case, directories, receipts):
    """Return original ranges, None for a raw grid, or [] for unresolved provenance."""
    info = case.info
    filename = str(info["path"]).replace("\\", "/")
    directories = tuple(dict.fromkeys((case.path.parent.parent, *directories)))
    if case.sparse:
        return _sparse_ranges(info, Path(filename), directories)
    if not (
        info.get("row_sources")
        or info.get("parser") == "organized"
        or "/results/organisation-" in filename
    ):
        return None

    for directory in directories:
        if directory not in receipts:
            receipts[directory] = _read_receipt(directory / "collection.json")
        report = receipts[directory]
        try:
            documents = report.get("documents") or []
            document = next(
                (
                    doc
                    for doc in documents
                    if doc["source"].get("sha256") == info.get("sha256")
                    and (doc["path"] == str(case.path) or doc["source"]["path"] == info["path"])
                ),
                None,
            )
            raw = {doc["path"]: doc for doc in report.get("raw_documents") or []}
            if document is None or not raw or document["path"] in raw:
                continue
            ranges = source_ranges(report, document, raw)
            if any(raw[span["path"]]["source"]["rows"] != span["rows"] for span in ranges):
                continue
            return _validate_ranges(ranges, info["rows"], raw)
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            continue

    try:
        return _validate_ranges(info.get("row_sources") or [], info["rows"], {})
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return []


def _sparse_ranges(info, recorded, directories):
    candidates = (
        recorded,
        *(folder / "results" / recorded.parent.name / recorded.name for folder in directories),
    )
    for path in dict.fromkeys(candidates):
        try:
            if path.stat().st_size > 32 * 1024**2:
                continue
            data = path.read_bytes()
            if sha256(data).hexdigest() != info.get("sha256"):
                continue
            manifest = json.loads(data)
            if manifest.get("format") == FORMAT:
                return _validate_ranges(manifest["sources"], info["rows"], {})
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            continue
    return []


def _validate_ranges(ranges, rows, raw):
    first, result = 1, []
    for span in ranges:
        count = span["rows"]
        if span["first_row"] != first or type(count) is not int or count < 0:
            raise ValueError("Invalid report record ranges")
        if count:
            source = raw.get(span["path"], {}).get("source", {})
            result.append(
                (first, source.get("path"), span.get("source_sha256") or source.get("sha256"))
            )
        first += count
    if first != rows + 1:
        raise ValueError("Report record ranges do not cover the analysis")
    return result


def build_report(
    reader: WorkspaceReader,
    title,
    description="",
    *,
    bookmarks_only=True,
    respect_filters=True,
    row_ids=None,
    limit=2000,
    timeline=None,
    coverage=None,
    collection_directories=(),
    display_timezone="UTC",
    language="fr",
):
    from fireblade.core.i18n import english_text
    from fireblade.core.timestamps import case_time

    if not isinstance(title, str) or not title.strip() or len(title) > 500:
        raise ValueError("Titre de rapport requis (500 caractères maximum)")
    if type(limit) is not int or not 1 <= limit <= 10000:
        raise ValueError("Rapport limité à 1 à 10000 constats")

    def escape(value):
        return html.escape("" if value is None else str(value), quote=True)

    if language not in ("en", "fr"):
        raise ValueError("Choose English or French for the report.")

    def tr(fr, en):
        return en if language == "en" else fr

    def diagnostic(value):
        # Only these fields are generated diagnostic sentences. The source
        # path, title, caption, column names and every evidence value below
        # are escaped without any localization pass.
        return english_text(str(value)) if language == "en" and value is not None else value

    unavailable = tr("Indisponible", "Unavailable")
    result = ReportParts()
    for part in [
        f'<!doctype html><html lang="{language}"><head><meta charset="utf-8">',
        "<title>" + escape(title) + "</title><style>",
        "body{font:11pt sans-serif;color:#182333;max-width:1100px;margin:35px auto;padding:20px}",
        "h1{color:#174b73}h2{border-bottom:2px solid #457b9d;padding-top:20px}",
        "table{border-collapse:collapse;width:100%;margin:12px 0;table-layout:fixed}",
        "th,td{border:1px solid #ccd5df;padding:7px;text-align:left;vertical-align:top;overflow-wrap:anywhere}",
        "th{background:#eaf1f7;width:25%}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:10pt monospace}",
        ".note{background:#fff3c4;padding:10px}.warning{color:#8b320c}.muted{color:#4f6074}",
        "@media print{body{margin:0;padding:0}h2{page-break-before:auto}table{page-break-inside:avoid}}",
        "</style></head><body><h1>" + escape(title) + "</h1>",
        "<p>"
        + tr("Généré le ", "Generated on ")
        + escape(case_time(datetime.now(UTC), display_timezone))
        + "</p>",
        "<pre>" + escape(description) + "</pre>",
        '<p class="muted">'
        + tr(
            "Les constats ci-dessous sont des éléments à examiner. Les empreintes sources sont celles enregistrées à l’import ; leur présence ne prouve pas une nouvelle vérification de la source.",
            "The findings below are evidence for review. Source fingerprints were recorded at import; they do not establish that the source has been verified again.",
        )
        + "</p>",
        "<p>"
        + tr("Périmètre : ", "Scope: ")
        + (
            tr("signets et notes", "bookmarks and notes")
            if bookmarks_only
            else tr("enregistrements", "records")
        )
        + (
            tr(" · filtres de chaque analyse appliqués", " · each analysis's filters applied")
            if respect_filters
            else tr(" · filtres ignorés", " · filters ignored")
        )
        + (
            tr(" · sélection explicite de lignes", " · explicit row selection")
            if row_ids is not None
            else ""
        )
        + tr(f" · maximum {limit} constats.</p>", f" · maximum {limit} findings.</p>"),
    ]:
        result.append(part)
    result.append("<h2>" + tr("Contrôle de couverture", "Coverage check") + "</h2>")
    if coverage is None:
        result.append(
            '<p class="warning">'
            + tr(
                "Aucun contrôle de couverture joint. Ce rapport ne démontre pas la complétude de la collecte.",
                "No coverage check attached. This report does not demonstrate collection completeness.",
            )
            + "</p>"
        )
    else:
        result.append(
            "<p>"
            + tr("Instantané du ", "Snapshot of ")
            + escape(case_time(coverage.get("created"), display_timezone))
            + " · "
            + (
                tr("à actualiser", "outdated — refresh required")
                if coverage.get("stale")
                else tr("dernier contrôle réalisé", "last check performed")
            )
            + "</p>"
        )
        result.append(
            "<p>"
            + escape(diagnostic(coverage.get("scope", "")))
            + "</p><pre>"
            + escape(json.dumps(coverage.get("counts", {}), ensure_ascii=False))
            + "</pre>"
        )
        issues = [
            item
            for item in coverage.get("findings", [])
            if item.get("severity") in ("error", "warning")
        ]
        for item in issues[:100]:
            result.append(
                '<p class="warning">'
                + escape(diagnostic(item.get("stage")))
                + " · "
                + escape(item.get("path"))
                + " : "
                + escape(diagnostic(item.get("reason")))
                + "</p><p>"
                + escape(diagnostic(item.get("action")))
                + "</p>"
            )
        if len(issues) > 100:
            result.append(
                '<p class="warning">'
                + tr(
                    "Détail limité aux 100 premiers points ; exporter le bilan JSON complet.",
                    "Details limited to the first 100 findings; export the complete JSON report.",
                )
                + "</p>"
            )
    if timeline is not None:
        image = base64.b64decode(timeline["png"], validate=True)
        if len(image) > 2 * 1024 * 1024 or not image.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("Capture de chronologie invalide ou trop volumineuse")
        result.append(
            "<h2>"
            + tr("Chronologie graphique", "Timeline chart")
            + "</h2><p>"
            + escape(timeline["caption"])
            + "</p>"
        )
        result.append(
            '<img alt="'
            + tr("Vue graphique de la chronologie", "Graphical view of the timeline")
            + '" width="680" style="max-width:100%;height:auto" src="data:image/png;base64,'
            + timeline["png"]
            + '">'
        )
    records, errors, remaining = 0, [], limit
    omitted = abbreviated = 0
    directories = tuple(Path(directory) for directory in collection_directories)
    receipts = {}
    for document in reader.documents:
        reader.check()
        result.append("<h2>" + escape(evidence_name(document.source_info["path"])) + "</h2>")
        info = document.source_info
        result.append(
            "<table>"
            + "".join(
                "<tr><th>" + escape(label) + "</th><td><pre>" + escape(value) + "</pre></td></tr>"
                for label, value in [
                    (tr("Analyse", "Analysis"), document.path),
                    ("Source", info["path"]),
                    (
                        tr("SHA-256 à l’import", "SHA-256 at import"),
                        info.get("sha256", unavailable),
                    ),
                    (tr("Taille source", "Source size"), info.get("size", unavailable)),
                    (tr("Lignes importées", "Imported rows"), info.get("rows", unavailable)),
                    (
                        tr("Filtres appliqués", "Filters applied"),
                        describe_view(document.view, info.get("headers", []), language=language)
                        if respect_filters
                        else tr("Aucun filtre", "No filter"),
                    ),
                ]
            )
            + "</table>"
        )
        try:
            with reader.open(document) as case:
                ranges = _original_ranges(case, directories, receipts)
                starts = [span[0] for span in ranges] if ranges else []
                view = document.view if respect_filters else View()
                where, args = case.where(view)
                clauses = []
                if bookmarks_only:
                    clauses.append("events.__row_id IN (SELECT row_id FROM bookmarks)")
                if row_ids is not None:
                    ids = row_ids.get(document.path, [])
                    if len(ids) > 10000 or any(type(i) is not int or i < 1 for i in ids):
                        raise ValueError("Sélection du rapport invalide")
                    clauses.append("events.__row_id IN (SELECT unnest(?::BIGINT[]))")
                    args.append(ids)
                if clauses:
                    where += (" AND " if where else " WHERE ") + " AND ".join(clauses)
                count = case.db.execute("SELECT count(*) FROM events" + where, args).fetchone()[0]
                result.append(
                    "<p>"
                    + tr(
                        f"{count} correspondance(s) dans cette analyse.",
                        f"{count} match(es) in this analysis.",
                    )
                    + "</p>"
                )
                cursor = case.db.execute(
                    f"SELECT {record_columns(case, 'events.*')}, (SELECT note FROM bookmarks b WHERE b.row_id=events.__row_id AND b.column_id=-1), "
                    "(SELECT list(struct_pack(field_index := b.column_id, text := b.note) ORDER BY b.column_id) "
                    " FROM bookmarks b WHERE b.row_id=events.__row_id AND b.column_id>=0) "
                    "FROM events" + where + " ORDER BY __row_id LIMIT ?",
                    args + [remaining],
                )
                included = 0
                while row := cursor.fetchone():
                    reader.check()
                    included += 1
                    row_id = row[0]
                    source_path = source_hash = None
                    if starts:
                        start, path, source_hash = ranges[bisect_right(starts, row_id) - 1]
                        row_id -= start - 1
                        source_path = row[2] or path
                    label = (
                        tr("Enregistrement source nº ", "Source record no. ")
                        if ranges != []
                        else tr("Ligne d’analyse nº ", "Analysis row no. ")
                    )
                    result.append(f"<h3>{label}{row_id}</h3>")
                    if row[-2] is not None:
                        result.append(
                            '<pre class="note">'
                            + tr("Note : ", "Note: ")
                            + escape(row[-2])
                            + "</pre>"
                        )
                    result.append("<table>")
                    if source_path:
                        result.append(
                            f"<tr><th>Source</th><td><pre>{escape(source_path)}</pre></td></tr>"
                        )
                    if starts:
                        result.append(
                            "<tr><th>"
                            + tr("SHA-256 à l’import", "SHA-256 at import")
                            + "</th><td><pre>"
                            + escape(source_hash or unavailable)
                            + "</pre></td></tr>"
                        )
                    for column, value in fields_from_record(case, row[:-2]):
                        name = case.headers[column]
                        value = "∅" if value is None else str(value)
                        if len(value) > 20000:
                            abbreviated += 1
                            value = value[:20000] + tr(
                                "\n[Valeur abrégée dans le rapport ; valeur complète dans l’analyse.]",
                                "\n[Value shortened in the report; the complete value is in the analysis.]",
                            )
                        result.append(
                            "<tr><th>"
                            + escape(name)
                            + "</th><td><pre>"
                            + escape(value)
                            + "</pre></td></tr>"
                        )
                    for annotation in row[-1] or []:
                        column = annotation["field_index"]
                        name = (
                            case.headers[column]
                            if 0 <= column < len(case.headers)
                            else tr("Colonne ", "Column ") + str(column)
                        )
                        result.append(
                            '<tr class="cell-note"><th>'
                            + tr("Note de cellule (", "Cell note (")
                            + escape(name)
                            + ")</th><td><pre>"
                            + escape(annotation["text"])
                            + "</pre></td></tr>"
                        )
                    result.append("</table>")
                records += included
                remaining -= included
                omitted += max(0, count - included)
                if count > included:
                    result.append(
                        '<p class="warning">'
                        + tr(
                            "Résultats partiels : limite du rapport atteinte. Les autres constats restent dans les analyses.",
                            "Partial results: report limit reached. Other findings remain in the analyses.",
                        )
                        + "</p>"
                    )
        except Exception as exc:
            from fireblade.core.errors import OperationCancelled

            if isinstance(exc, OperationCancelled):
                raise
            errors.append(str(exc))
            result.append(
                '<p class="warning">'
                + tr("Analyse non incluse : ", "Analysis not included: ")
                + escape(exc)
                + "</p>"
            )
    result.append(
        "<hr><p>"
        + tr(
            f"{records} constat(s) inclus · {len(errors)} analyse(s) en erreur.",
            f"{records} finding(s) included · {len(errors)} analysis/analyses in error.",
        )
        + "</p></body></html>"
    )
    reader.check()
    return dict(
        html="\n".join(result),
        records=records,
        errors=errors,
        omitted=omitted,
        abbreviated=abbreviated,
    )


def write_report(target, report, documents, *, pdf=False):
    target = Path(target).resolve()
    protected = [doc.path for doc in documents] + [doc.source_info["path"] for doc in documents]
    if protected_destination(target, protected):
        raise ValueError("Le rapport ne peut pas écraser une analyse ou sa source")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=target.parent, suffix=".partial", delete=False
        ) as stream:
            temporary = Path(stream.name)
            if not pdf:
                stream.write(report["html"].encode("utf-8"))
        if pdf:
            from fireblade.core.pdf_export import html_to_pdf

            html_to_pdf(report["html"], temporary, title="Fireblade — rapport d’investigation")
        from fireblade.core.case_package import check_cancelled

        check_cancelled()
        os.replace(temporary, target)
        return str(target)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)
