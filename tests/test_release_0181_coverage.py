"""Coverage identities use the exact Host response, including versioned assets."""

import copy
import hashlib
import json
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from fireblade.web.server import create_app
from scripts.audit import js_coverage


class _PageScripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and (src := dict(attrs).get("src")):
            self.urls.append(src)


@pytest.fixture(scope="module")
def host_capture(tmp_path_factory):
    # Capture the HTTP document and every script it names. No production hash
    # helper derives the expected response; the actual response bytes do.
    with TestClient(create_app(tmp_path_factory.mktemp("coverage-host") / "cases")) as client:
        response = client.get("/")
        assert response.status_code == 200
        assert 'id="memory-add"' in response.text
        page = _PageScripts()
        page.feed(response.text)
        assert page.urls
        assert all("?v=" in url for url in page.urls)
        scripts, hashes = [], {}
        for url in page.urls:
            result = client.get(url)
            assert result.status_code == 200
            name = Path(urlsplit(url).path).name
            source = result.content
            assert source == (js_coverage.STATIC / name).read_bytes()
            digest = hashlib.sha1(source).hexdigest()
            hashes[name] = digest
            scripts.append(
                {
                    "url": str(result.url),
                    "sha1": digest,
                    "functions": [
                        {
                            "functionName": "",
                            "ranges": [
                                {
                                    "startOffset": 0,
                                    "endOffset": len(source.decode("utf-8").encode("utf-16-le"))
                                    // 2,
                                    "count": 1,
                                }
                            ],
                        }
                    ],
                }
            )
    capture = {
        "revision": js_coverage.build_hash(),
        "document_hashes": [hashlib.sha1(response.content).hexdigest()],
        "hashes": hashes,
        "scripts": scripts,
        "touched": ["button#memory-add"],
        "capture_errors": [],
    }
    return response.content, capture


def _dump(folder, capture):
    folder.mkdir()
    (folder / "capture.json").write_text(json.dumps(capture), encoding="utf-8")


def test_real_host_html_and_exact_versioned_scripts_are_accepted(tmp_path, host_capture):
    html, capture = host_capture
    raw = (js_coverage.STATIC / "index.html").read_bytes()
    assert html != raw
    assert hashlib.sha1(html).hexdigest() != hashlib.sha1(raw).hexdigest()
    folder = tmp_path / "coverage"
    _dump(folder, capture)
    assert js_coverage.touched(folder) == {"button#memory-add"}
    assert (js_coverage.touched.valid, js_coverage.touched.stale) == (1, 0)
    merged = js_coverage.merge(folder)
    assert set(merged) == set(capture["hashes"])
    assert all(slot["ran"].any() for slot in merged.values())


@pytest.mark.parametrize(
    "change",
    [
        "raw-html",
        "changed-html",
        "foreign-reference",
        "foreign-document",
        "script-source",
        "script-instance",
    ],
)
def test_foreign_document_or_changed_script_never_counts_as_touched(tmp_path, host_capture, change):
    html, original = host_capture
    capture = copy.deepcopy(original)
    if change == "raw-html":
        capture["document_hashes"] = [
            hashlib.sha1((js_coverage.STATIC / "index.html").read_bytes()).hexdigest()
        ]
    elif change == "changed-html":
        capture["document_hashes"] = [hashlib.sha1(html + b"<!-- changed -->").hexdigest()]
    elif change == "foreign-reference":
        altered = html.replace(b'src="static/', b'src="foreign/', 1)
        assert altered != html
        capture["document_hashes"] = [hashlib.sha1(altered).hexdigest()]
    elif change == "foreign-document":
        capture["document_hashes"].append(hashlib.sha1(b"foreign document").hexdigest())
    elif change == "script-source":
        name = next(iter(capture["hashes"]))
        capture["hashes"][name] = hashlib.sha1(b"changed script source").hexdigest()
    else:
        # A current per-file hash must not hide a changed individual instance.
        capture["scripts"][0]["sha1"] = hashlib.sha1(b"changed script instance").hexdigest()
    folder = tmp_path / "coverage"
    _dump(folder, capture)
    assert js_coverage.touched(folder) == set()
    assert (js_coverage.touched.valid, js_coverage.touched.stale) == (0, 1)
