"""What a case has already imported, keyed by the evidence's own digest.

Importing the same export twice is the most ordinary mistake in this job: a
folder is re-selected, a sub-folder is dragged in beside its parent, two copies
of one KAPE output land in the same case. The index is keyed by the digest of
the source file, qualified by filename for EVTX without demonstrable records:
an empty log's channel name is evidence not contained in those bytes.

The index lives beside the collections of one case, never inside a collection,
so a second import can ask what the first already read.
"""

import json
import os
import tempfile
import threading
from pathlib import Path

NAME = "import-index.json"
_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


def _update_lock(target):
    # Cooperating writers in this process serialize the read/merge/replace.
    # Separate processes can still race; missing index receipts cost rereads,
    # never modification of evidence or already-published analyses.
    key = os.path.normcase(str(target.parent.resolve() / target.name))
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


def path_for(folder):
    return Path(folder) / NAME


def load(folder):
    """digest -> what read it. A damaged index costs duplicates, never an import."""
    target = path_for(folder)
    try:
        data = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("format") != "fireblade-import-index":
        return {}
    if not isinstance(data.get("files"), dict):
        return {}
    return {str(key): value for key, value in data["files"].items() if isinstance(value, dict)}


def usable(record):
    """A durable completed receipt, not an attempt, duplicate, or warning."""
    if record.get("empty_verified") is True:
        return record.get("status") in ("attention", "complete")
    analyses = record.get("analyses")
    return (
        record.get("status") == "complete"
        and isinstance(analyses, list)
        and bool(analyses)
        and all(isinstance(path, str) and Path(path).is_file() for path in analyses)
    )


def update(folder, records):
    """Merge durable new receipts atomically for writers in this process."""
    target = path_for(folder)
    with _update_lock(target):
        files = load(folder)
        added = 0
        for digest, record in records.items():
            if not digest or usable(files.get(digest, {})):
                continue
            files[digest] = record
            added += 1
        if not added and target.is_file():
            return added
        payload = dict(format="fireblade-import-index", version=1, files=files)
        temporary = None
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                errors="backslashreplace",
                dir=target.parent,
                prefix=target.name + ".",
                suffix=".partial",
                delete=False,
            ) as stream:
                temporary = Path(stream.name)
                json.dump(payload, stream, ensure_ascii=False, indent=2)
            os.replace(temporary, target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return added
