"""Transient rendezvous between a Host import worker and its browser."""

import threading
import uuid

from fireblade.core.errors import OperationCancelled
from fireblade.core.protected_zip import ImportPasswords


class ArchivePasswordPrompt:
    def __init__(self, cancel):
        self.cancel = cancel
        self.condition = threading.Condition()
        self.question = None
        self.answer = None
        self.passwords = ImportPasswords(self.request)

    def request(self, archive, retry):
        with self.condition:
            # Several file-reader threads may encounter protected ZIPs at once.
            self.condition.wait_for(lambda: self.question is None or self.cancel.is_set())
            if self.cancel.is_set():
                raise OperationCancelled()
            self.question = {"id": uuid.uuid4().hex, "archive": str(archive), "retry": retry}
            try:
                self.condition.wait_for(lambda: self.answer is not None or self.cancel.is_set())
                if self.cancel.is_set():
                    raise OperationCancelled()
                return self.answer
            finally:
                self.question = self.answer = None
                self.condition.notify_all()

    def pending(self):
        with self.condition:
            if self.question and self.answer is None and not self.cancel.is_set():
                return self.question.copy()
            return None

    def submit(self, token, password):
        with self.condition:
            if (
                not self.question
                or self.question["id"] != token
                or self.answer is not None
                or self.cancel.is_set()
            ):
                return False
            self.answer = password.encode("utf-8")
            self.condition.notify_all()
            return True

    def stop(self):
        with self.condition:
            self.cancel.set()
            self.answer = None
            self.condition.notify_all()
        self.passwords.clear()
