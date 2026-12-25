"""Case review cards derived from registered source ranges and collection provenance."""

from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import duckdb

from fireblade.core import artifact_checklist as guide
from fireblade.core import case_workspace as ws
from fireblade.core.collection_organization import artifact_name
from fireblade.web import case_information, english, row_tags, tracking
from fireblade.web import checklist_evidence as evidence


@lru_cache(maxsize=8)
def _report_sources(report, signature):
    """Retain the small provenance index, not the full collection report."""
    origins = []
    data = evidence._json(report)
    for item in data["files"]:
        for run in item.get("runs", []):
            for output in run.get("outputs", []):
                if output.get("analysis") and output.get("csv"):
                    label = output.get("family") or artifact_name(run["tool"], output["csv"])
                    name = Path(item["path"].replace("\\", "/")).name
                    origins.append((output["analysis"], english.english_text(label), name))
    return origins


def _collection_origins(folder, aliases, external, notes):
    origins = {}
    parents = dict.fromkeys(
        root for area in (folder, *external) for root in case_information.portable_roots(area)
    )
    for parent in parents:
        for report in parent.glob("collections/*/collection.json"):
            if report.resolve() != report:
                continue
            try:
                stat = report.stat()
                for path, label, name in _report_sources(
                    report, (stat.st_ino, stat.st_ctime_ns, stat.st_size)
                ):
                    raw = evidence._spelling(folder, path, aliases, external)
                    if raw:
                        origins[raw] = (label, name)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                notes.append(
                    "A collection report could not be read. Its registered source metadata was used where available."
                )
    return origins


def _source_family(library, info):
    name = evidence._label(info)
    parser = info.get("parser") or "native"
    label = artifact_name(parser, name)
    if parser == "native" and label == artifact_name("native", ""):
        label = library._family_of(
            {"source_info": info, "source": info.get("path"), "label": info.get("label")}
        )
    return english.english_text(label), name


_GUIDE_KEYS = {
    "srum": "srum",
    "evtx": "event-logs",
    "appcompatcache": "shimcache",
    "mft and usn": "file-system",
    **{entry[1].casefold(): key for key, entry in guide.CHECKS.items()},
}


def _family_review(key, label, progress):
    if key in guide.CHECKS:
        entry = guide.entry(key, progress)
    else:
        entry = dict(
            id=key,
            platform="Case",
            areas=[],
            prompt="Review the registered source records.",
            **guide._fields(progress),
        )
    return dict(
        entry,
        label=label,
        sources=[],
        tagged_count=0,
        action_id=progress.get("action_id"),
        source_records=progress.get("source_records", []),
    )


def inventory(library, identifier, data=None):
    folder, sources, aliases, external, _, notes = evidence._state(library, identifier)
    if data is None:
        data = ws.load(folder)
    tracking.restore_observation_rows(folder, data)
    tags = row_tags.row_labels(data)
    origins = _collection_origins(folder, aliases, external, notes) if sources else {}
    reviews = data.get("artifact_reviews", {})
    families = {}
    for source in sources.values():
        raw = source.raw
        doc = source.document
        grid = evidence._local(folder, doc["path"], aliases, external)
        if grid is None or evidence._local(folder, str(raw), external=external) is None:
            notes.append("A registered source is missing. Its records were omitted.")
            continue
        if raw in origins:
            label, name = origins[raw]
        elif raw == grid:
            label, name = _source_family(library, doc["source"])
        else:
            try:
                with evidence._source_db(library, identifier, raw) as (_, info, _, _):
                    label, name = _source_family(library, info)
            except (OSError, ValueError, KeyError, TypeError, duckdb.Error):
                notes.append("A registered source is unreadable. Its records were omitted.")
                continue
        key = (
            _GUIDE_KEYS.get(label.casefold()) or "family-" + sha256(label.encode()).hexdigest()[:32]
        )
        if key not in families:
            families[key] = _family_review(key, label, reviews.get(key, guide.DEFAULT))
        # Family links and tags share the tracking API's reference format.
        record = (
            raw.relative_to(folder).as_posix() if raw.is_relative_to(folder) else raw.as_posix()
        )
        families[key]["sources"].append(
            dict(
                record=record,
                label=name,
                recorded_path=doc["path"],
                analysis=None if source.closed else source.index,
                closed_index=source.index if source.closed else None,
                first_row=source.first,
                rows=source.count,
            )
        )
        families[key]["tagged_count"] += sum(
            int(line) <= source.count for line in tags.get(record, {})
        )
    for key, progress in reviews.items():
        if key not in families and progress.get("family_label"):
            family = _family_review(key, progress["family_label"], progress)
            family["tagged_count"] = None
            families[key] = family
    return families, tags, list(dict.fromkeys(notes))


def tagged_page(family, tags, offset, limit):
    rows = []
    skipped = 0
    for source in family["sources"]:
        for line, label in sorted(
            tags.get(source["record"], {}).items(), key=lambda pair: int(pair[0])
        ):
            if int(line) > source["rows"]:
                continue
            if skipped < offset:
                skipped += 1
            elif len(rows) == limit:
                return {"rows": rows, "next_offset": offset + limit}
            else:
                rows.append(
                    dict(
                        record=source["record"], line=int(line), source=source["label"], tags=label
                    )
                )
    return {"rows": rows, "next_offset": None}
