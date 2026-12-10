"""Compare two completed folder-import campaigns without publishing evidence rows.

Every raw source grid is identified by the original relative source path, reader
and ordered schema; every persisted row (including its source row ID) is hashed
in order. Differences are counted by column, never printed as record values.
This qualifies parser equivalence, not just the two campaigns' total row counts.
"""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from itertools import zip_longest
from pathlib import Path

from fireblade.core.engine import Case


def receipt(path):
    candidate = path.resolve()
    if candidate.is_dir():
        reports = list(candidate.glob("cases/*/collections/*/collection.json"))
        if len(reports) != 1:
            raise ValueError("Choose a benchmark directory with exactly one collection receipt")
        candidate = reports[0]
    data = json.loads(candidate.read_text(encoding="utf-8"))
    if data.get("format") != "fireblade-collection" or data.get("status") != "complete":
        raise ValueError("A completed collection receipt is required")
    root = Path(data["source"]).resolve()
    if not root.is_dir():
        raise ValueError("The original folder must still be available for the comparison")
    return candidate.parent.resolve(), root, data


def source_name(root, entry):
    # This comparison deliberately refuses ambiguous virtual/container member
    # names. Compare a mounted folder of native sources, not transient extracts.
    path = Path(entry["path"]).resolve()
    if not path.is_relative_to(root):
        raise ValueError("This campaign includes transient archive members; use a native folder")
    return path.relative_to(root).as_posix()


def load_import(path):
    directory, root, data = receipt(path)
    raw = data.get("raw_documents") or data["documents"]
    documents = {item["path"]: item for item in raw}
    if len(documents) != len(raw):
        raise ValueError("A collection contains duplicate raw analysis paths")
    statuses = {}
    grids = defaultdict(list)
    seen = set()
    for entry in data["files"]:
        name = source_name(root, entry)
        if name in statuses:
            raise ValueError("A collection has ambiguous repeated source paths")
        readers = Counter()
        for run in entry.get("runs", []):
            tool = run["tool"]
            readers[(tool, str(run.get("status", "")))] += 1
            for output in run.get("outputs", []):
                analysis = output.get("analysis")
                if not analysis:
                    continue
                if analysis not in documents or analysis in seen:
                    raise ValueError("A raw analysis is missing or referenced twice")
                seen.add(analysis)
                target = Path(analysis).resolve()
                if not target.is_relative_to(directory) or not target.is_file():
                    raise ValueError("A raw grid is missing or outside its benchmark collection")
                info = documents[analysis]["source"]
                headers = tuple(info["headers"])
                grids[(name, tool, headers)].append((target, int(info["rows"])))
        statuses[name] = (
            str(entry.get("status", "")),
            str(entry.get("sha256", "")),
            tuple(sorted(readers.items())),
        )
    if seen != set(documents):
        raise ValueError("A collection contains raw grids without an original source reference")
    return statuses, grids


def stored_rows(path, headers, count):
    """Stream original fields and exact row IDs, excluding user/profile derivations."""
    case = Case(path, read_only=True)
    try:
        if tuple(case.info["headers"]) != headers or int(case.info["rows"]) != count:
            raise ValueError("Stored grid metadata differs from the import receipt")
        fields = ",".join(case.column(index) for index in range(len(headers)))
        cursor = case.db.execute(f"SELECT __row_id,{fields} FROM events ORDER BY __row_id")
        row_id = 0
        while rows := cursor.fetchmany(2048):
            for record in rows:
                row_id += 1
                if record[0] != row_id:
                    raise ValueError("An original analysis has non-contiguous row identifiers")
                yield record
        if row_id != count:
            raise ValueError("Stored records differ from the import receipt count")
    finally:
        case.close()


def fingerprint(path, headers, count):
    digest = hashlib.sha256()
    for row in stored_rows(path, headers, count):
        digest.update(json.dumps(row, ensure_ascii=True, separators=(",", ":")).encode())
        digest.update(b"\n")
    return count, digest.hexdigest()


def key_label(key):
    name, reader, headers = key
    return dict(
        source=name,
        reader=reader,
        schema_sha256=hashlib.sha256(json.dumps(headers, ensure_ascii=True).encode()).hexdigest(),
        columns=len(headers),
    )


def differences(left, right, headers):
    counts = Counter()
    missing = object()
    from contextlib import closing

    with (
        closing(stored_rows(left[0], headers, left[1])) as first,
        closing(stored_rows(right[0], headers, right[1])) as second,
    ):
        for a, b in zip_longest(first, second, fillvalue=missing):
            if a is missing or b is missing:
                counts[-1] += 1
                continue
            for index, (x, y) in enumerate(zip(a[1:], b[1:], strict=True)):
                if x != y:
                    counts[index] += 1
    return [
        {
            "column": headers[index] if index >= 0 else "(missing record)",
            "index": index,
            "differences": count,
        }
        for index, count in sorted(counts.items())
    ]


def compare(before, after):
    left_status, left_grids = load_import(before)
    right_status, right_grids = load_import(after)
    changed_sources = [
        name
        for name in sorted(set(left_status) | set(right_status))
        if left_status.get(name) != right_status.get(name)
    ]
    left_identity, right_identity = hashlib.sha256(), hashlib.sha256()
    mismatches = []
    matching_grids = matching_rows = matching_cells = 0
    for key in sorted(set(left_grids) | set(right_grids)):
        headers = key[2]
        left = left_grids.get(key, [])
        right = right_grids.get(key, [])
        a = sorted(fingerprint(path, headers, count) for path, count in left)
        b = sorted(fingerprint(path, headers, count) for path, count in right)
        for identity, values in ((left_identity, a), (right_identity, b)):
            if values:
                identity.update(
                    json.dumps([key, values], ensure_ascii=True, separators=(",", ":")).encode()
                )
                identity.update(b"\n")
        if a == b:
            matching_grids += len(a)
            matching_rows += sum(count for count, _digest in a)
            matching_cells += sum(count for count, _digest in a) * len(headers)
            continue
        mismatch = dict(
            key_label(key),
            before_grids=len(a),
            after_grids=len(b),
            before_rows=sum(n for n, _digest in a),
            after_rows=sum(n for n, _digest in b),
        )
        if len(left) == len(right) == 1:
            mismatch["differing_columns"] = differences(left[0], right[0], headers)
        mismatches.append(mismatch)
    return dict(
        status="equivalent" if not changed_sources and not mismatches else "different",
        source_entries_before=len(left_status),
        source_entries_after=len(right_status),
        changed_source_dispositions_or_sha256=changed_sources,
        raw_grids_before=sum(map(len, left_grids.values())),
        raw_grids_after=sum(map(len, right_grids.values())),
        rows_before=sum(count for grids in left_grids.values() for _path, count in grids),
        rows_after=sum(count for grids in right_grids.values() for _path, count in grids),
        exact_matching_grids=matching_grids,
        exact_matching_rows=matching_rows,
        exact_matching_cells=matching_cells,
        raw_grid_corpus_sha256_before=left_identity.hexdigest(),
        raw_grid_corpus_sha256_after=right_identity.hexdigest(),
        mismatches=mismatches,
        caveat="Exact ordered original source-grid values including row IDs; no record values emitted. Transient archive members are unsupported for this comparison.",
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", required=True, type=Path)
    parser.add_argument("--after", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    if args.output.exists():
        parser.error("Choose a new comparison report")
    result = compare(args.before, args.after)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


if __name__ == "__main__":
    raise SystemExit(0 if main()["status"] == "equivalent" else 1)
