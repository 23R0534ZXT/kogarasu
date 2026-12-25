"""JSON workspace snapshots, independent of Qt and database connections."""

import base64
import json
import os
import tempfile
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path

from fireblade.core.models import AnalysisSnapshot, View

MAX_SESSION_BYTES = 64 * 1024 * 1024  # bounded metadata, no fixed analysis-count ceiling
_DEFAULT_VIEW = asdict(View())


class SessionMetadataTooLarge(ValueError):
    """The session cannot be represented within the reader's metadata budget."""

    def __init__(self):
        super().__init__("Session metadata exceeds its memory budget")


def compact_view(view):
    """Version 1 readers restore missing view fields from the View defaults."""
    return {
        key: value
        for key, value in view.items()
        if key not in _DEFAULT_VIEW
        or type(value) is not type(_DEFAULT_VIEW[key])
        or value != _DEFAULT_VIEW[key]
    }


def _session_document(doc):
    # Reader verification and Host preparation state belong to collection.json.
    # Desktop and Host session readers consume these five snapshot fields.
    entry = {
        key: doc[key] for key in ("path", "source", "view", "header", "web_display") if key in doc
    }
    if isinstance(entry.get("view"), dict):
        entry["view"] = compact_view(entry["view"])
    return entry


def collection_session_payload(documents):
    return {
        "format": "fireblade-session",
        "version": 1,
        "active": 0,
        "documents": [_session_document(doc) for doc in documents],
        "closed": [],
    }


def encoded_session_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8", errors="backslashreplace"
    )


def collection_session_bytes(documents):
    """Exact UTF-8 bytes of the collection's persisted v1 session, streamed by entry."""
    envelope = len(encoded_session_json(collection_session_payload([])))
    docs_size = sum(len(encoded_session_json(_session_document(doc))) for doc in documents)
    return envelope + docs_size + max(0, len(documents) - 1)


def resolve_analysis_path(path, parents=None):
    """Resolve a session member, amortizing repeated same-directory lookups.

    A collection often has thousands of databases in one analyses/ directory.
    Resolve the parent once for the batch, but still resolve leaf links and
    special components individually so aliases remain duplicate identities.
    Preserve Windows' native normalization.
    """
    path = Path(path)
    if parents is None or os.name == "nt" or path.name in ("", ".", ".."):
        return path.resolve()
    parent = path.parent
    if parent not in parents:
        parents[parent] = parent.resolve()
    candidate = parents[parent] / path.name
    return candidate.resolve() if candidate.is_symlink() else candidate


def _entry(snapshot):
    entry = dict(
        path=snapshot.path,
        source=snapshot.source_info,
        view=compact_view(asdict(snapshot.view)),
        header=base64.b64encode(snapshot.header_state).decode("ascii"),
    )
    if snapshot.web_display is not None:
        entry["web_display"] = snapshot.web_display
    return entry


def write_session(path, snapshots, active, closed=()):
    """Open tabs, and the analyses closed but kept in the case.

    A closed tab is not a deleted analysis: it stays in the session so the navigation
    tree can list it and open it again. A session may therefore hold no open tab at all
    while still describing the case, which is why an empty tab list is allowed when
    closed analyses are present.
    """
    if not snapshots and not closed:
        raise ValueError("Une session doit contenir au moins une analyse")
    if type(active) is not int or not (
        0 <= active < len(snapshots) or (not snapshots and active == -1)
    ):
        raise ValueError("Onglet actif invalide")
    path = Path(path).resolve()
    seen = set()
    parents = {}
    for snapshot in (*snapshots, *closed):
        target = resolve_analysis_path(path.parent / Path(snapshot.path), parents)
        if target in seen:
            raise ValueError(f"Analyse dupliquée : {target}")
        seen.add(target)
    # Encode one document at a time. JSONEncoder.iterencode with indentation
    # emits many Python-level fragments per header/setting, which becomes a
    # severe publish bottleneck for thousands of grids. The C encoder is
    # compact and the per-document stream retains the exact byte ceiling.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            "wb", dir=path.parent, suffix=".partial", delete=False
        ) as output:
            temporary = Path(output.name)
            written = 0

            def emit(encoded):
                nonlocal written
                written += len(encoded)
                if written > MAX_SESSION_BYTES:
                    raise ValueError("Session metadata exceeds its memory budget")
                output.write(encoded)

            def entries(items):
                for index, snapshot in enumerate(items):
                    if index:
                        emit(b",")
                    # POSIX paths can contain surrogateescaped filename bytes.
                    # Preserve those as JSON escapes, rather than corrupting
                    # the identity or producing an invalid UTF-8 session.
                    emit(encoded_session_json(_entry(snapshot)))

            emit(
                f'{{"format":"fireblade-session","version":1,"active":{active},"documents":['.encode()
            )
            entries(snapshots)
            emit(b'],"closed":[')
            entries(closed)
            emit(b"]}")
        if temporary.stat().st_size > MAX_SESSION_BYTES:
            raise ValueError("Session metadata exceeds its memory budget")
        os.replace(temporary, path)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def read_session_payload(path, *, max_bytes=None):
    limit = MAX_SESSION_BYTES if max_bytes is None else max_bytes
    with Path(path).open("rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        if size > limit:
            raise ValueError("Session metadata exceeds its memory budget")
        raw = stream.read(size + 1)
    if len(raw) > limit:
        raise ValueError("Session metadata exceeds its memory budget")
    if len(raw) != size:
        raise ValueError("The session metadata changed while reading it")
    return json.loads(raw)


def read_session(path, with_closed=False, *, retain_unavailable=None):
    path = Path(path)
    payload = read_session_payload(path)
    return snapshots_from_payload(
        path,
        payload,
        with_closed=with_closed,
        copy_values=False,
        retain_unavailable=retain_unavailable,
    )


def snapshots_from_payload(
    path, payload, *, with_closed=False, copy_values=True, retain_unavailable=None
):
    """Validate a decoded session from a committed, byte-bounded receipt.

    Publication may already hold the data that just produced a session file.
    Reuse that payload, while retaining the normal file-size limit, missing
    paths, duplicate paths, view and active-index validation.
    """
    path = Path(path)
    if path.stat().st_size > MAX_SESSION_BYTES:
        raise ValueError("Session metadata exceeds its memory budget")
    if (
        not isinstance(payload, dict)
        or payload.get("format") != "fireblade-session"
        or payload.get("version") != 1
    ):
        raise ValueError("Format de session Fireblade inconnu")
    documents = payload.get("documents")
    if not isinstance(documents, list):
        raise ValueError("Liste des analyses invalide")
    snapshots, seen = _snapshots(
        path, documents, set(), copy_values=copy_values, retain_unavailable=retain_unavailable
    )
    closed = []
    if with_closed or not snapshots:
        entries = payload.get("closed") or []
        if not isinstance(entries, list):
            raise ValueError("Liste des analyses fermées invalide")
        closed, _ = _snapshots(
            path, entries, seen, copy_values=copy_values, retain_unavailable=retain_unavailable
        )
    if not snapshots and not closed:
        raise ValueError("Une session doit contenir au moins une analyse")
    active = payload.get("active", 0)
    if type(active) is not int or not (
        0 <= active < len(snapshots) or (not snapshots and active == -1)
    ):
        raise ValueError("Onglet actif invalide")
    return (snapshots, active, closed) if with_closed else (snapshots, active)


def _snapshots(path, documents, seen, *, copy_values=True, retain_unavailable=None):
    """Session entries to snapshots, refusing a missing or repeated analysis."""
    snapshots = []
    parents = {}
    for doc in documents:
        target = path.parent / Path(doc["path"])
        unavailable = retain_unavailable is not None and retain_unavailable(target)
        if not unavailable:
            target = resolve_analysis_path(target, parents)
        if (not unavailable and not target.is_file()) or target in seen:
            raise ValueError(f"Analyse absente ou dupliquée : {target}")
        seen.add(target)
        view = View.from_dict(doc["view"], copy_values=copy_values)
        web_display = doc.get("web_display")
        if web_display is not None and not isinstance(web_display, dict):
            raise ValueError("Disposition web invalide")
        snapshots.append(
            AnalysisSnapshot(
                str(target),
                deepcopy(doc["source"]) if copy_values else doc["source"],
                view,
                base64.b64decode(doc["header"], validate=True),
                deepcopy(web_display) if copy_values else web_display,
            )
        )
    return snapshots, seen
