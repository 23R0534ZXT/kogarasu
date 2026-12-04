"""Transient rendezvous between a Host import worker and its browser."""

import threading
import uuid

from fireblade.core.errors import OperationCancelled
from fireblade.core.protected_zip import ArchiveCredentialSkipped, ImportPasswords

SKIP = object()


class ArchivePasswordPrompt:
    def __init__(self, cancel):
        self.cancel = cancel
        self.condition = threading.Condition()
        self.question = None
        self.answer = None
        self.passwords = ImportPasswords(self.request)

    def request(self, archive, retry, profiles=None, identity=None):
        with self.condition:
            # Several file-reader threads may encounter protected archives at once.
            self.condition.wait_for(lambda: self.question is None or self.cancel.is_set())
            if self.cancel.is_set():
                raise OperationCancelled()
            self.question = {"id": uuid.uuid4().hex, "archive": str(archive), "retry": retry}
            if identity:
                self.question["identity"] = identity
            if profiles:
                self.question["profiles"] = [{"id": key, "label": label} for key, label in profiles]
            try:
                self.condition.wait_for(lambda: self.answer is not None or self.cancel.is_set())
                if self.cancel.is_set():
                    raise OperationCancelled()
                if self.answer is SKIP:
                    raise ArchiveCredentialSkipped()
                return self.answer
            finally:
                self.question = self.answer = None
                self.condition.notify_all()

    def pending(self):
        with self.condition:
            if self.question and self.answer is None and not self.cancel.is_set():
                return self.question.copy()
            return None

    def submit(self, token, password, profile=None, identity=None):
        with self.condition:
            if (
                not self.question
                or self.question["id"] != token
                or self.answer is not None
                or self.cancel.is_set()
            ):
                return False
            profiles = self.question.get("profiles")
            if self.question.get("identity"):
                if not isinstance(identity, bytes) or not identity or len(identity) > 1024 * 1024:
                    return False
                self.answer = (password.encode("utf-8"), identity)
            elif identity is not None:
                return False
            elif profiles:
                profile = profile or profiles[0]["id"]
                if profile not in {item["id"] for item in profiles}:
                    return False
                self.answer = (password.encode("utf-8"), profile)
            else:
                self.answer = password.encode("utf-8")
            self.condition.notify_all()
            return True

    def skip(self, token):
        with self.condition:
            if (
                not self.question
                or self.question["id"] != token
                or self.answer is not None
                or self.cancel.is_set()
            ):
                return False
            self.answer = SKIP
            self.condition.notify_all()
            return True

    def stop(self):
        with self.condition:
            self.cancel.set()
            self.answer = None
            self.condition.notify_all()
        self.passwords.clear()
