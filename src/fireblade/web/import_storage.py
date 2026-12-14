"""Case-owned import directories on storage mounted by the Host administrator."""

import json
import os
import re
import threading
import uuid
from contextlib import suppress
from pathlib import Path

from fireblade.core.investigations import IMPORT_DESTINATIONS_RECORD
from fireblade.core.layout import write_json

LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
TOKEN = re.compile(r"[0-9a-f]{32}")


def _directory(path):
    return path.is_dir() and not path.is_symlink() and path.resolve() == path


def _owner_record(target):
    # Keep the identity beside the import tree so a partial erasure cannot
    # remove the only way to recognize the original destination on retry.
    return target.with_name(f".case-{target.name}.json")


class ImportStorage:
    def __init__(self, library):
        self.library = library
        self._allocation = threading.Lock()
        self.root = Path(
            os.getenv("FIREBLADE_IMPORT_STORAGE") or library.root / ".import-storage"
        ).absolute()

    def _volumes(self):
        if not _directory(self.root):
            return {}
        return {
            entry.name: entry
            for entry in sorted(self.root.iterdir())
            if LABEL.fullmatch(entry.name) and _directory(entry)
        }

    @staticmethod
    def _read(path):
        if path.is_symlink():
            raise ValueError("Invalid import storage record.")
        if not path.exists():
            return {}
        if not path.is_file() or path.stat().st_size > 64 * 1024:
            raise ValueError("Invalid import storage record.")
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Invalid import storage record.")
        return data

    def _registered(self, folder):
        data = self._read(folder / IMPORT_DESTINATIONS_RECORD)
        if any(
            not LABEL.fullmatch(label) or not isinstance(token, str) or not TOKEN.fullmatch(token)
            for label, token in data.items()
        ):
            raise ValueError("Invalid import storage record.")
        return data

    def _attached(self, folder, label, volume, token):
        if volume is None:
            raise ValueError(f"Import destination '{label}' is unavailable. Reconnect its drive.")
        target = volume / folder.name
        if not _directory(target) or self._read(_owner_record(target)) != {"token": token}:
            raise ValueError(f"Import destination '{label}' is unavailable. Reconnect its drive.")
        return target

    def options(self, identifier):
        folder = self.library.folder(identifier)
        registered = self._registered(folder)
        default = {"id": "", "name": "Case storage", "path": str(folder), "available": True}
        choices = [default]
        volumes = self._volumes()
        for label in sorted(volumes.keys() | registered.keys()):
            volume = volumes.get(label)
            reason = ""
            if volume is None:
                reason = "disconnected"
            elif not os.access(volume, os.W_OK | os.X_OK):
                reason = "no write access"
            elif label in registered:
                try:
                    self._attached(folder, label, volume, registered[label])
                except (OSError, ValueError):
                    reason = "reconnect the original drive"
            choices.append(
                {
                    "id": label,
                    "name": label,
                    "path": str(self.root / label / identifier),
                    "available": not reason,
                    "reason": reason,
                }
            )
        return choices

    def folder(self, identifier, label, *, create=False):
        folder = self.library.folder(identifier)
        if label == "":
            return folder
        if not isinstance(label, str) or not LABEL.fullmatch(label):
            raise ValueError("Choose a configured import destination.")
        volume = self._volumes().get(label)
        if volume is None:
            raise ValueError(f"Import destination '{label}' is unavailable. Reconnect its drive.")
        if not os.access(volume, os.W_OK | os.X_OK):
            raise ValueError(f"Import destination '{label}' lacks write or directory access.")
        registered = self._registered(folder)
        if label in registered:
            return self._attached(folder, label, volume, registered[label])
        if not create:
            return volume
        with self._allocation, self.library.lock(identifier):
            registered = self._registered(folder)
            if label in registered:
                return self._attached(folder, label, volume, registered[label])
            target = volume / identifier
            target.mkdir(exist_ok=True)
            if not _directory(target):
                raise ValueError("Invalid case directory on the import destination.")
            # Recover a directory prepared before the case registry was committed.
            owner = _owner_record(target)
            record = self._read(owner)
            if not record:
                if any(target.iterdir()):
                    raise ValueError("The chosen import directory already contains other files.")
                record = {"token": uuid.uuid4().hex}
                write_json(owner, record)
            token = record.get("token")
            if not isinstance(token, str) or not TOKEN.fullmatch(token) or set(record) != {"token"}:
                raise ValueError("Invalid import storage owner.")
            registered[label] = token
            write_json(folder / IMPORT_DESTINATIONS_RECORD, registered)
            return target

    def attached(self, folder, *, required=False):
        registered = self._registered(folder)
        if not registered:
            return {}
        volumes = self._volumes()
        attached = {}
        for label, token in registered.items():
            try:
                attached[label] = self._attached(folder, label, volumes.get(label), token)
            except (OSError, ValueError):
                if required:
                    raise
        return attached

    def unavailable(self, folder):
        labels = self._registered(folder).keys() - self.attached(folder).keys()
        return {self.root / label / folder.name / "collections": label for label in labels}

    def unavailable_for(self, folder, analysis):
        if not analysis.is_relative_to(self.root):
            return ""
        parts = analysis.relative_to(self.root).parts
        if len(parts) != 6 or parts[1] != folder.name or parts[2] != "collections":
            return ""
        label = parts[0]
        token = self._registered(folder).get(label)
        if not token:
            return ""
        try:
            self._attached(folder, label, self.root / label, token)
        except (OSError, ValueError):
            return label
        return ""

    @staticmethod
    def release(areas):
        for area in areas:
            if not area.exists():
                with suppress(OSError):
                    _owner_record(area).unlink(missing_ok=True)
