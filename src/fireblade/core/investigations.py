"""Persistent investigation catalogue. Listing cases never opens an analysis."""

import copy
import json
import os
import re
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fireblade.core.layout import write_json
from fireblade.core.sessions import MAX_SESSION_BYTES, write_session
from fireblade.core.timestamps import case_zone

ENVIRONMENTS = {
    "unspecified": "Non précisé",
    "windows": "Windows",
    "linux": "Linux",
    "mixed": "Mixte",
}
STATUSES = {"open": "En cours", "closed": "Terminé", "archived": "Archivé"}
HISTORY_LIMIT = 10
IMPORT_DESTINATIONS_RECORD = ".import-destinations.json"


_LAST_STAMP = [None]


def now():
    """Wall-clock UTC, strictly increasing within a process.

    Two saves in a tight loop can share a microsecond; if ``updated`` ties, the
    history sort falls back to the random ``revision`` and the oldest retained
    version becomes non-deterministic. Nudge the clock by one microsecond so
    ``updated`` always reflects save order.
    """
    stamp = datetime.now(UTC)
    if _LAST_STAMP[0] is not None and stamp <= _LAST_STAMP[0]:
        stamp = _LAST_STAMP[0] + timedelta(microseconds=1)
    _LAST_STAMP[0] = stamp
    return stamp.isoformat()


class UnknownCase(FileNotFoundError, ValueError):
    """No case of this identifier in the library: a malformed or a removed one.

    Both bases keep the callers that already treat a bad identifier as a
    ValueError, or a missing case record as a FileNotFoundError, unchanged.
    """


def session_counts_match(data, opened, closed=None):
    """A session can be valid JSON and still omit a registered analysis."""
    return len(opened) == data["analysis_count"] and (
        closed is None or len(closed) == data.get("closed_analysis_count", 0)
    )


class InvestigationLibrary:
    def __init__(self, root):
        self.root = Path(root).resolve()

    def folder(self, identifier):
        if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{32}", identifier):
            raise UnknownCase("Identifiant de case invalide")
        folder = self.root / identifier
        if folder.is_symlink():
            raise ValueError("Le dossier du case est un lien")
        return folder

    def read(self, identifier):
        path = self.folder(identifier) / "case.json"
        try:
            size = path.stat().st_size
        except FileNotFoundError as exc:
            raise UnknownCase("Case introuvable") from exc
        if size > 256 * 1024:
            raise ValueError("Fiche de case limitée à 256 Ko")
        data = json.loads(path.read_text(encoding="utf-8"))
        if (
            not isinstance(data, dict)
            or data.get("format") != "fireblade-case"
            or data.get("version") != 1
            or data.get("id") != identifier
        ):
            raise ValueError("Fiche de case invalide")
        data.setdefault("display_timezone", "UTC")
        self.validate(data)
        return data

    @staticmethod
    def validate(data):
        if not isinstance(data, dict):
            raise ValueError("Fiche de case invalide")
        archive = data.get("storage_archive")
        if archive is not None:
            if (
                not isinstance(archive, dict)
                or not isinstance(archive.get("path"), str)
                or not archive["path"]
                or len(archive["path"]) > 32768
                or not isinstance(archive.get("sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", archive["sha256"])
                or type(archive.get("bytes")) is not int
                or not 0 < archive["bytes"] <= 4 * 1024**4
            ):
                raise ValueError("Référence d’archive de case invalide")
        if "hide_empty_columns" in data and type(data["hide_empty_columns"]) is not bool:
            raise ValueError("Invalid column visibility preference.")
        empty_column_revision = data.get("empty_column_revision", 0)
        if type(empty_column_revision) is not int or empty_column_revision < 0:
            raise ValueError("Invalid column visibility revision.")
        hidden = data.get("hidden_columns", [])
        if not isinstance(hidden, list) or not all(
            isinstance(name, str) and name for name in hidden
        ):
            raise ValueError("Invalid hidden columns.")
        case_zone(data.get("display_timezone", "UTC"))
        name, description = data.get("name"), data.get("description")
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name) > 120
            or any(c in name for c in "\0\r\n")
        ):
            raise ValueError("Nom de case : 1 à 120 caractères, sur une ligne")
        if not isinstance(description, str) or len(description) > 4000 or "\0" in description:
            raise ValueError("Description limitée à 4000 caractères")
        if data.get("environment") not in ENVIRONMENTS or data.get("status") not in STATUSES:
            raise ValueError("Type ou statut de case invalide")
        session = data.get("session")
        if session is not None and (
            not isinstance(session, str)
            or not re.fullmatch(r"session-[0-9a-f]{32}\.fireblade-session", session)
        ):
            raise ValueError("Référence de session invalide")
        if type(data.get("analysis_count")) is not int or data["analysis_count"] < 0:
            raise ValueError("Nombre d’analyses invalide")
        closed_count = data.get("closed_analysis_count", 0)
        if type(closed_count) is not int or closed_count < 0:
            raise ValueError("Nombre d’analyses fermées invalide")
        if (session is None) != (data["analysis_count"] == 0 and closed_count == 0):
            raise ValueError("Session et nombre d’analyses incohérents")
        for field in ("created", "updated", "last_opened"):
            value = data.get(field)
            if value is None and field == "last_opened":
                continue
            if not isinstance(value, str) or len(value) > 50:
                raise ValueError("Date du case invalide")
            datetime.fromisoformat(value)
        if not isinstance(data.get("revision"), str) or not re.fullmatch(
            r"[0-9a-f]{32}", data["revision"]
        ):
            raise ValueError("Révision du case invalide")
        collections = data.get("collections")
        if not isinstance(collections, list) or len(collections) > 1000:
            raise ValueError("Liste des collectes invalide")
        for entry in collections:
            if (
                not isinstance(entry, dict)
                or not isinstance(entry.get("path"), str)
                or not entry["path"]
                or len(entry["path"]) > 32768
                or not isinstance(entry.get("name"), str)
                or len(entry["name"]) > 256
            ):
                raise ValueError("Référence de collecte invalide")
        active = data.get("active_collection")
        if active is not None and active not in [item["path"] for item in collections]:
            raise ValueError("Collecte active absente du case")
        if (
            len(
                json.dumps(data, ensure_ascii=False, indent=2).encode(
                    "utf-8", errors="backslashreplace"
                )
            )
            > 256 * 1024
        ):
            raise ValueError("Fiche de case limitée à 256 Ko")

    def list(self):
        if not self.root.exists():
            return [], []
        cases, errors = [], []
        for folder in self.root.iterdir():
            if not re.fullmatch(r"[0-9a-f]{32}", folder.name):
                continue
            try:
                cases.append(self.read(folder.name))
            except (OSError, ValueError, TypeError, KeyError) as exc:
                errors.append(f"{folder.name} : {exc}")
                try:
                    history = self.history(folder.name)
                except (OSError, ValueError):
                    history = []
                if history:
                    recovered = copy.deepcopy(history[0])
                    recovered["recovery_needed"] = True
                    cases.append(recovered)
        cases.sort(key=lambda item: (item["updated"], item["id"]), reverse=True)
        return cases, errors

    @contextmanager
    def lock(self, identifier, _active=False):
        # OS locks are released after a crash; the small lock file may remain.
        folder = self.folder(identifier)
        path = folder / "case.lock"
        if _active:
            # Keep the lease outside the case so its directory can be removed
            # while the lock is held, including on Windows.
            leases = self.root / ".case-leases"
            leases.mkdir(exist_ok=True)
            if leases.resolve() != leases:
                raise ValueError("Le verrou du case est un lien")
            path = leases / f"{identifier}.lock"
        if path.is_symlink():
            raise ValueError("Le verrou du case est un lien")
        with path.open("a+b") as stream:
            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                message = (
                    "Ce case est déjà ouvert dans une autre fenêtre."
                    if _active
                    else "Ce case est en cours d’enregistrement dans une autre fenêtre."
                )
                raise ValueError(message) from exc
            try:
                if _active and not folder.is_dir():
                    raise UnknownCase("Case introuvable")
                yield
            finally:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

    def lease(self, identifier):
        return self.lock(identifier, _active=True)

    def create(
        self,
        name,
        description="",
        environment="unspecified",
        status="open",
        *,
        display_timezone="UTC",
        hide_empty_columns=None,
        empty_column_revision=None,
        hidden_columns=None,
    ):
        identifier = uuid.uuid4().hex
        stamp = now()
        data = dict(
            format="fireblade-case",
            version=1,
            id=identifier,
            name=name.strip() if isinstance(name, str) else name,
            description=description,
            environment=environment,
            display_timezone=display_timezone,
            status=status,
            created=stamp,
            updated=stamp,
            last_opened=None,
            session=None,
            analysis_count=0,
            collections=[],
            active_collection=None,
            revision=uuid.uuid4().hex,
        )
        if hide_empty_columns is not None:
            data["hide_empty_columns"] = hide_empty_columns
        if empty_column_revision is not None:
            data["empty_column_revision"] = empty_column_revision
        if hidden_columns is not None:
            data["hidden_columns"] = hidden_columns
        self.validate(data)
        folder = self.folder(identifier)
        folder.mkdir(parents=True)
        try:
            write_json(folder / "case.json", data)
        except BaseException:
            folder.rmdir()
            raise
        return data

    def update(self, identifier, expected_revision=None, **fields):
        if set(fields) - {
            "name",
            "description",
            "environment",
            "status",
            "last_opened",
            "display_timezone",
            "hide_empty_columns",
        }:
            raise ValueError("Champs de case non modifiables")
        with self.lock(identifier):
            data = self.read(identifier)
            self.check_revision(data, expected_revision)
            data.update(fields, updated=now(), revision=uuid.uuid4().hex)
            if "hide_empty_columns" in fields:
                # Apply the case preference without rewriting every grid's layout.
                data["empty_column_revision"] = data.get("empty_column_revision", 0) + 1
            self.validate(data)
            write_json(self.folder(identifier) / "case.json", data)
        return data

    def record_collections(self, identifier, collections, expected_revision=None):
        """Register durable import receipts without rewriting an analysis session."""
        with self.lock(identifier):
            data = self.read(identifier)
            self.check_revision(data, expected_revision)
            if data["collections"] == collections:
                return data
            data.update(collections=collections, updated=now(), revision=uuid.uuid4().hex)
            self.validate(data)
            write_json(self.folder(identifier) / "case.json", data)
        return data

    def set_column_hidden(self, identifier, name, hidden):
        if not isinstance(name, str) or not name or type(hidden) is not bool:
            raise ValueError("Choose a column and its visibility.")
        with self.lock(identifier):
            data = self.read(identifier)
            columns = data.get("hidden_columns", [])
            if hidden == (name in columns):
                return columns
            columns = (
                [*columns, name] if hidden else [column for column in columns if column != name]
            )
            data.update(hidden_columns=columns, updated=now(), revision=uuid.uuid4().hex)
            self.validate(data)
            write_json(self.folder(identifier) / "case.json", data)
            return columns

    @staticmethod
    def check_revision(data, expected):
        if expected is not None and data["revision"] != expected:
            raise ValueError("Ce case a été modifié ailleurs. Rouvrez-le avant de l’enregistrer.")

    def session_path(self, data):
        return self.folder(data["id"]) / data["session"] if data["session"] else None

    def history(self, identifier, *, require_readable=False):
        """Validated manifests, newest first. Never load analysis databases."""
        folder = self.folder(identifier) / "History"
        if not folder.exists() or folder.is_symlink():
            return []
        result = []
        # Path.glob can suppress directory read errors. Pruning must see them.
        paths = folder.iterdir() if require_readable else folder.glob("*.json")
        for path in paths:
            if path.suffix != ".json":
                continue
            try:
                if path.is_symlink() or path.stat().st_size > 256 * 1024:
                    continue
                data = json.loads(path.read_text(encoding="utf-8"))
                self.validate(data)
                if (
                    data.get("format") != "fireblade-case"
                    or data.get("version") != 1
                    or data["id"] != identifier
                    or path.stem != data["revision"]
                ):
                    continue
                result.append(data)
            except OSError:
                if require_readable:
                    raise
            except (ValueError, KeyError, TypeError):
                continue
        return sorted(result, key=lambda item: (item["updated"], item["revision"]), reverse=True)

    def restore(self, identifier, revision, expected_revision=None):
        """Restore workspace/metadata; annotation history lives in the databases."""
        from fireblade.core.sessions import read_session

        with self.lock(identifier):
            previous = next(
                (item for item in self.history(identifier) if item["revision"] == revision), None
            )
            if previous is None:
                raise ValueError("Version de récupération introuvable")
            session = self.session_path(previous)
            if session:
                opened, _, closed = read_session(session, with_closed=True)
                if not session_counts_match(previous, opened, closed):
                    raise ValueError("Nombre d’analyses incohérent dans la session enregistrée.")
            try:
                current = self.read(identifier)
            except (OSError, ValueError, TypeError, KeyError):
                current = None
            if current is not None:
                self.check_revision(current, expected_revision)
            restored = copy.deepcopy(previous)
            restored.update(revision=uuid.uuid4().hex, updated=now())
            folder = self.folder(identifier)
            history_path = folder / "History" / (restored["revision"] + ".json")
            self.validate(restored)
            write_json(history_path, restored)
            try:
                write_json(folder / "case.json", restored)
            except BaseException:
                history_path.unlink(missing_ok=True)
                raise
            try:
                self.prune_history(identifier, None, restored["revision"])
            except OSError:
                pass  # Cleanup cannot turn a committed restore into a failure.
            return restored

    def prune_history(self, identifier, previous=None, current_revision=None):
        folder = self.folder(identifier)
        if current_revision is None:
            current_revision = self.read(identifier)["revision"]
        # A partial scan cannot establish which sessions are unreferenced.
        histories = self.history(identifier, require_readable=True)
        # The clock may have moved backwards since the previous process ran.
        # Always keep the committed revision within the retention limit.
        histories.sort(key=lambda item: item["revision"] != current_revision)
        if not histories or histories[0]["revision"] != current_revision:
            return
        retained = {item["session"] for item in histories[:HISTORY_LIMIT]}
        retained.add(previous)
        for old in histories[HISTORY_LIMIT:]:
            try:
                (folder / "History" / (old["revision"] + ".json")).unlink()
            except OSError:
                retained.add(old["session"])
        for old in folder.glob("session-*.fireblade-session"):
            if old.name not in retained:
                try:
                    old.unlink()
                except OSError:
                    pass

    def save(
        self,
        identifier,
        snapshots,
        active,
        collections,
        active_collection,
        expected_revision,
        closed=(),
    ):
        if (snapshots and (type(active) is not int or not 0 <= active < len(snapshots))) or (
            not snapshots and active != -1
        ):
            raise ValueError("Session ou onglet actif invalide")
        with self.lock(identifier):
            data = self.read(identifier)
            self.check_revision(data, expected_revision)
            folder = self.folder(identifier)
            session = None
            if snapshots or closed:
                session = folder / ("session-" + uuid.uuid4().hex + ".fireblade-session")
                write_session(session, snapshots, active, closed)
                if session.stat().st_size > MAX_SESSION_BYTES:
                    session.unlink()
                    raise ValueError("Session metadata exceeds its memory budget")
            previous = data["session"]
            data.update(
                session=session.name if session else None,
                analysis_count=len(snapshots),
                closed_analysis_count=len(closed),
                collections=collections,
                active_collection=active_collection,
                updated=now(),
                revision=uuid.uuid4().hex,
            )
            history_path = None
            try:
                self.validate(data)
                history_folder = folder / "History"
                if history_folder.is_symlink():
                    raise ValueError("Le dossier de récupération est un lien")
                history_folder.mkdir(exist_ok=True)
                history_path = history_folder / (data["revision"] + ".json")
                write_json(history_path, data)
                write_json(folder / "case.json", data)
            except BaseException:
                if session:
                    session.unlink(missing_ok=True)
                if history_path:
                    history_path.unlink(missing_ok=True)
                raise
            try:
                self.prune_history(identifier, previous, data["revision"])
            except OSError:
                pass  # The new case/session are already safely committed.
            return data
