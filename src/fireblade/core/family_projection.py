"""Reuse verified artifact families in the first global projection."""

import hashlib
import itertools
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import duckdb

from fireblade.core.sparse_union import FIELD_COLUMN, FORMAT, PREFIX


def _update(digest, value):
    digest.update(
        json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    )
    digest.update(b"\n")


def _stamp(path, analyses):
    path = Path(path)
    if path.parent != analyses or analyses.is_symlink() or os.path.lexists(str(path) + ".wal"):
        raise ValueError("Unstable family projection input")
    file = path.lstat()
    if not stat.S_ISREG(file.st_mode) or file.st_nlink != 1 or not file.st_ino:
        raise ValueError("Unstable family projection file")
    return [str(path), file.st_dev, file.st_ino, file.st_size, file.st_mtime_ns, file.st_ctime_ns]


def input_signature(collection, sources):
    """Bind the complete source layout, origin, selected clocks and checkpointed DBs."""
    digest = hashlib.sha256()
    try:
        analyses = collection.output / "analyses"
        if analyses.resolve(strict=True) != analyses:
            return None
        for doc, origin in sources:
            _update(
                digest,
                [
                    _stamp(doc["path"], analyses),
                    doc["source"],
                    doc.get("view"),
                    origin,
                ],
            )
        return digest.hexdigest()
    except (OSError, KeyError, TypeError, ValueError):
        return None


def _family_signature(collection, document, inputs):
    digest = hashlib.sha256()
    signature = [
        1,
        inputs,
        document["source"],
        _stamp(document["path"], collection.output / "analyses"),
    ]
    if "family_base_clock" in document:
        signature.append(document["family_base_clock"])
    _update(digest, signature)
    return digest.hexdigest()


def remember_family(collection, document, sources, before):
    """Record only a family produced while all its raw inputs kept their identity."""
    try:
        if before and input_signature(collection, sources) == before:
            document["family_projection"] = _family_signature(collection, document, before)
    except (OSError, KeyError, TypeError, ValueError):
        pass


class FamilyChanged(ValueError):
    """An optional intermediate stopped matching its original records."""


@dataclass(eq=False)
class Family:
    document: dict
    sources: list
    starts: dict
    indices: list
    inputs: str
    columns: dict


@dataclass
class FamilyRun:
    family: Family
    members: list


def still_current(collection, family):
    try:
        return (
            input_signature(collection, family.sources) == family.inputs
            and _family_signature(collection, family.document, family.inputs)
            == family.document["family_projection"]
        )
    except (OSError, KeyError, TypeError, ValueError):
        return False


def verified_reuse(collection, families):
    reused = set(families.values())
    if not reused:
        return {}
    if not all(still_current(collection, family) for family in reused):
        raise FamilyChanged("A family or original analysis changed while it was copied")
    return {
        "projected_from_families": {
            "families": len(reused),
            "sources": len(families),
            "rows": sum(
                doc["source"]["rows"]
                for family in reused
                for doc, _ in family.sources
                if doc["path"] in families
            ),
        }
    }


def verified_families(collection, sources, positions, *, dense_target=False):
    from fireblade.core.collection_organization import column_keys
    from fireblade.core.sessions import MAX_SESSION_BYTES

    documents = getattr(collection, "compact_families", ())
    if not documents:
        return {}
    groups = {}
    for member in sources:
        groups.setdefault(member[1][0], []).append(member)
    by_path = {}
    for document in documents:
        info = document["source"]
        compact = info.get("storage_format") == FORMAT
        if not document.get("family_projection") or (dense_target and compact):
            continue
        if not compact and not dense_target and document.get("family_base_clock") is not True:
            continue
        members = groups.get(info.get("label"))
        if not members:
            continue
        try:
            signature = input_signature(collection, members)
            if (
                not signature
                or _family_signature(collection, document, signature)
                != document["family_projection"]
            ):
                continue
            manifest = Path(info["path"])
            if manifest.parent.parent != collection.output / "results" or manifest.is_symlink():
                continue
            with manifest.open("rb") as stream:
                body = stream.read(MAX_SESSION_BYTES + 1)
            if len(body) > MAX_SESSION_BYTES or hashlib.sha256(body).hexdigest() != info["sha256"]:
                continue
            data = json.loads(body)
            if (
                data["format"] != (FORMAT if compact else "organized-union-v1")
                or data["rows"] != info["rows"]
            ):
                continue
            keys, starts, first = {}, {}, 1
            for ref, (raw, _origin) in zip(data["sources"], members, strict=True):
                count = raw["source"]["rows"]
                if (ref["path"], ref["first_row"], ref["rows"], ref["source_sha256"]) != (
                    raw["path"],
                    first,
                    count,
                    raw["source"]["sha256"],
                ):
                    raise ValueError("Inconsistent family provenance")
                starts[raw["path"]] = first
                first += count
                for key in column_keys(raw["source"]["headers"]):
                    keys.setdefault(key, positions[key])
            prefix = PREFIX if compact else 3
            if first - 1 != info["rows"] or len(keys) + prefix != len(info["headers"]):
                continue
            family = Family(
                document,
                members,
                starts,
                [None] * prefix + list(keys.values()),
                signature,
                {} if compact else {key: prefix + i for i, key in enumerate(keys)},
            )
            by_path.update(dict.fromkeys(starts, family))
        except (OSError, KeyError, TypeError, ValueError):
            continue  # Older, changed or absent intermediates take the canonical path.
    return by_path


def _view(document):
    from fireblade.core.models import View

    view = document.get("view") or {}
    return View.from_json(view) if isinstance(view, str) else View.from_dict(view)


def prepared_runs(collection, sources, setup, projection, families, *, dense_target=False):
    from fireblade.core.collection_organization import _prepared_sources

    if not families:
        yield from _prepared_sources(collection, sources, setup, projection)
        return

    for family, members in itertools.groupby(sources, lambda item: families.get(item[0]["path"])):
        if family is None:
            yield from _prepared_sources(collection, list(members), setup, projection)
        elif family.columns and not dense_target:
            # Bound the number of clock ranges in any one SQL statement.
            while group := list(itertools.islice(members, 256)):
                yield FamilyRun(family, group)
        else:
            yield FamilyRun(family, list(members))


def _dense_clocks(run):
    """Choose the original clock expression for each verified family row range."""
    from fireblade.core.collection_organization import column_keys
    from fireblade.core.sparse_union import _time_sql

    schemas, clocks, starts, used = {}, {}, [], set()
    for doc, _origin in run.members:
        if not doc["source"]["rows"]:
            continue
        headers = doc["source"]["headers"]
        view = _view(doc)
        schema = tuple(headers), tuple(view.timestamp_columns)
        if schema not in schemas:
            original = [run.family.columns[k] for k in column_keys(headers)]
            used.update(original)
            source = SimpleNamespace(
                headers=headers, sparse=False, column=lambda i, indices=original: f'"c{indices[i]}"'
            )
            clock = _time_sql(source, view)
            schemas[schema] = clocks.setdefault(clock, len(clocks))
        clock_id = schemas[schema]
        if not starts or clock_id != starts[-1][1]:
            starts.append((run.family.starts[doc["path"]], clock_id))
    if len(clocks) <= 1:
        return next(iter(clocks), "NULL::VARCHAR"), "", sorted(used)
    ranges = ",".join(f"({start},{clock_id})" for start, clock_id in starts)
    join = (
        f" ASOF JOIN (VALUES {ranges}) clocks(first_id,kind) ON events.__row_id >= clocks.first_id"
    )
    branches = " ".join(f"WHEN {i} THEN {sql}" for sql, i in clocks.items())
    return f"CASE clocks.kind {branches} END", join, sorted(used)


class FamilyReader:
    """One checked family handle and one bounded range in flight, in raw source order."""

    def __init__(self, collection, target, dense_width=None):
        self.collection, self.target = collection, target
        self.dense_width = dense_width
        self.source = self.family = None

    def close(self):
        from fireblade.core.collection_organization import _close_case

        if self.source is not None:
            _close_case(self.collection, self.source)
            self.source = self.family = None

    def _queries(self, run, shifted_row):
        from fireblade.core.sparse_projection import compact_fields

        family = run.family
        if not family.columns:
            query = "SELECT __row_id,c0,c1,c2,c3," + FIELD_COLUMN + " FROM events"
            projection = (
                f"{shifted_row},c0,c1,c2,c3,"
                f"map(list_select((SELECT positions FROM family_projection_indices),"
                f"list_transform(map_keys({FIELD_COLUMN}),k -> CASE WHEN k >= {PREFIX} AND k < {len(family.indices)} THEN k+1 "
                f"ELSE error('Invalid saved family field') END)),map_values({FIELD_COLUMN}))"
            )
            return query, projection
        columns = [f"c{i}" for i in range(3, len(family.indices))]
        fields = ",".join(columns)
        if self.dense_width is not None:
            destinations = ["NULL::VARCHAR"] * (self.dense_width - 3)
            for dest, name in zip(family.indices[3:], columns, strict=True):
                destinations[dest - 3] = name
            return (
                f"SELECT __row_id,c0,c1,c2,{fields} FROM events",
                f"{shifted_row},c0,c1,c2," + ",".join(destinations),
            )
        clock, join, selected = _dense_clocks(run)
        columns = [f"c{i}" for i in selected]
        fields = ",".join(columns)
        query = f"SELECT __row_id,c0,c1,c2,{clock} AS family_clock,{fields} FROM events{join}"
        projection = f"{shifted_row},c0,c1,c2,family_clock," + compact_fields(
            [family.indices[i] for i in selected], columns
        )
        return query, projection

    def append(self, run, offset, expected, references):
        self.collection.progress(f"Reusing artifact family: {len(run.members)} original grids")
        copied = 0
        state = getattr(self.collection, "progress_state", None)
        for written in self.copy(run, offset):
            copied += written
            if state is not None:
                state.organizing((offset + copied) / max(1, expected))
            self.collection.progress(f"Copying records: {offset + copied}/{expected} rows")
        start = offset
        for doc, _origin in run.members:
            count = doc["source"]["rows"]
            references.append(
                dict(
                    path=doc["path"],
                    source_sha256=doc["source"]["sha256"],
                    first_row=offset + 1,
                    rows=count,
                )
            )
            offset += count
        if offset != start + copied:
            raise FamilyChanged("A family range has missing source records")
        return offset

    def copy(self, run, offset):
        from fireblade.core.collection import check_cancel
        from fireblade.core.collection_organization import (
            MERGE_BATCH_BYTES,
            MERGE_BATCH_ROWS,
            _insert_stream,
            _register_case,
            _verify_range,
        )
        from fireblade.core.engine import Case
        from fireblade.core.layout_preview import rows_written

        family = run.family
        if self.family is not family:
            self.close()
            doc = family.document
            try:
                self.source = Case(doc["path"], settings=self.collection.settings, read_only=True)
                _register_case(self.collection, self.source)
                if (
                    not self.source.matches_source_info(doc["source"])
                    or _family_signature(self.collection, doc, family.inputs)
                    != doc["family_projection"]
                ):
                    raise FamilyChanged("The artifact family changed before the copy")
                if not family.columns:
                    self.target.db.execute(
                        "CREATE OR REPLACE TEMP TABLE family_projection_indices AS SELECT ?::JSON::INTEGER[] AS positions",
                        [json.dumps(family.indices)],
                    )
            except (OSError, KeyError, ValueError, duckdb.Error) as error:
                raise FamilyChanged("The artifact family is unavailable") from error
            self.family = family
        source = self.source
        first = family.starts[run.members[0][0]["path"]]
        count = sum(doc["source"]["rows"] for doc, _origin in run.members)
        if not count:
            return
        limit = min(MERGE_BATCH_BYTES, source.settings.memory_mb * 1024**2 // 4)
        batch = min(
            MERGE_BATCH_ROWS,
            max(1, limit * source.info["rows"] // max(1, source.path.stat().st_size)),
        )
        query, projection = self._queries(run, f"__row_id + ({offset + 1 - first})")
        for start in range(first, first + count, batch):
            check_cancel()
            last = min(first + count - 1, start + batch - 1)
            where = f" WHERE __row_id BETWEEN {start} AND {last}"
            try:
                _verify_range(source, start, last, where)
                with source.operation(), self.target.operation():
                    # The verified original storage columns exclude any derived presentation.
                    written = _insert_stream(
                        self.target.db,
                        source.db.sql(query + where),
                        projection,
                        into=getattr(self.target, "_union_insert", "events"),
                    )
                if written != last - start + 1:
                    raise FamilyChanged("Incomplete family projection")
            except (OSError, ValueError, duckdb.Error) as error:
                check_cancel()
                raise FamilyChanged("Unable to project the complete family range") from error
            rows_written(self.target, written)
            yield written
