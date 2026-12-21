import io
import tempfile

import pytest
from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient

from fireblade.core.investigations import InvestigationLibrary
from fireblade.core.rule_store import MAX_BYTES, RuleBook
from fireblade.web.server import create_app


class BoundedRead(io.BytesIO):
    def __init__(self, content, limit):
        super().__init__(content)
        self.limit = limit
        self.read_count = 0

    def read(self, size=-1):
        assert 0 < size <= self.limit
        self.read_count += 1
        return super().read(size)


def endpoint(app, path):
    return next(route.endpoint for route in app.routes if getattr(route, "path", None) == path)


def test_small_control_uploads_read_with_a_bounded_budget(tmp_path):
    root = tmp_path / "cases"
    root.mkdir()
    identifier = InvestigationLibrary(root).create("Review", "", "windows")["id"]
    app = create_app(root)
    with TestClient(app):
        rules = BoundedRead(RuleBook().to_bytes(), MAX_BYTES + 1)
        imported = endpoint(app, "/api/global-rules/import")(
            UploadFile(rules, filename="rules.json")
        )
        assert imported["imported"] == 0 and rules.read_count == 1
        indicators = BoundedRead(b"192.0.2.10\n", 8 * 1024 * 1024 + 1)
        result = endpoint(app, "/api/cases/{identifier}/ioc-list")(
            identifier, UploadFile(indicators, filename="indicators.txt")
        )
        assert result and indicators.read_count == 1


def test_interrupted_package_transfer_releases_its_own_stage(tmp_path, monkeypatch):
    root = tmp_path / "cases"
    root.mkdir()
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(staging))

    class Interrupted(io.BytesIO):
        def read(self, size=-1):
            raise OSError("interrupted synthetic transfer")

    app = create_app(root)
    with TestClient(app):
        handler = endpoint(app, "/api/cases/import-package")
        with pytest.raises(HTTPException):
            handler(UploadFile(Interrupted(), filename="case.fireblade"))
    assert not list(staging.glob("fireblade-import-*"))
