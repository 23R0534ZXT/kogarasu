"""Keep Writer profiles short without moving atomic report staging across volumes."""

import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname
from zipfile import ZipFile

import pytest

from fireblade.web import client_documents, writer_export

MARKUP = (
    "<html><body><h1>Profile regression</h1><p>Private synthetic evidence only.</p></body></html>"
)
CONTENT = (
    '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
    'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
    "<office:automatic-styles/><office:body><office:text><text:p>Converted fixture</text:p>"
    "</office:text></office:body></office:document-content>"
)


@pytest.mark.parametrize("output", ["pdf", "odt"])
@pytest.mark.parametrize("failure", [None, "renderer", "timeout", "publication"])
def test_deep_report_uses_private_system_profile_and_preserves_atomic_output(
    tmp_path, monkeypatch, output, failure
):
    reports = (
        tmp_path
        / "AppData/Local/Temp/pytest-of-runneradmin/pytest-0/audit-cases14"
        / ("0" * 32)
        / "reports"
    )
    reports.mkdir(parents=True)
    target = reports / ("delivered." + output)
    previous = b"previous deliverable, retained until atomic replacement"
    target.write_bytes(previous)
    calls, publications, style_calls = [], [], []
    real_replace = Path.replace
    real_styles = writer_export.include_list_styles

    def publish(source, destination):
        if Path(destination) == target:
            publications.append((source, destination))
            assert source.parent.parent == reports
            if failure == "publication":
                raise OSError("Synthetic publication failure")
        return real_replace(source, destination)

    def styles(*args, **kwargs):
        style_calls.append((args, kwargs))
        return real_styles(*args, **kwargs)

    def renderer(arguments, **options):
        assert options == dict(capture_output=True, timeout=180, check=False)
        assert arguments[0] == "private-writer" and "--headless" in arguments
        conversion = arguments[arguments.index("--convert-to") + 1]
        expected = (
            'pdf:writer_pdf_Export:{"SelectPdfVersion":{"type":"long","value":"1"}}'
            if output == "pdf"
            else "odt:writer8"
        )
        assert conversion == expected
        profile_uri = next(
            arg.partition("=")[2] for arg in arguments if arg.startswith("-env:UserInstallation=")
        )
        profile = Path(url2pathname(urlsplit(profile_uri).path))
        source = Path(arguments[-1])
        folder = Path(arguments[arguments.index("--outdir") + 1])
        calls.append(dict(profile=profile, profile_exists=profile.is_dir(), folder=folder))
        assert source.parent == folder and folder.parent == reports
        assert folder.stat().st_dev == reports.stat().st_dev
        with ZipFile(source) as document:
            assert "Profile regression" in "".join(
                ET.fromstring(document.read("word/document.xml")).itertext()
            )
        assert target.read_bytes() == previous
        # Model the native Windows observation: a deep case-scoped profile can
        # return success with no output. This is not a new product path limit.
        if failure is None and profile.is_relative_to(reports):
            return subprocess.CompletedProcess(arguments, 0, stdout=b"", stderr=b"")
        rendered = folder / ("report." + output)
        if output == "pdf":
            rendered.write_bytes(b"%PDF-1.4\n% synthetic renderer fixture\n")
        else:
            with ZipFile(rendered, "w") as package:
                package.writestr("mimetype", "application/vnd.oasis.opendocument.text")
                package.writestr("content.xml", CONTENT)
        calls[-1]["rendered"] = rendered.read_bytes()
        if failure == "timeout":
            raise subprocess.TimeoutExpired(arguments, 180, output=b"", stderr=b"")
        return subprocess.CompletedProcess(
            arguments, 9 if failure == "renderer" else 0, stdout=b"", stderr=b""
        )

    monkeypatch.setattr(
        shutil, "which", lambda name: "private-writer" if name == "soffice" else None
    )
    monkeypatch.setattr(subprocess, "run", renderer)
    monkeypatch.setattr(Path, "replace", publish)
    monkeypatch.setattr(writer_export, "include_list_styles", styles)
    with tempfile.TemporaryDirectory(prefix="fwp-") as temporary:
        system = Path(temporary).resolve()
        monkeypatch.setattr(tempfile, "tempdir", str(system))
        convert = getattr(client_documents, output)
        if failure == "publication":
            with pytest.raises(OSError, match="Synthetic publication failure"):
                convert(MARKUP, "Profile regression", target)
        elif failure:
            message = "renderer timed out" if failure == "timeout" else "could not be generated"
            with pytest.raises(ValueError, match=message):
                convert(MARKUP, "Profile regression", target)
        else:
            convert(MARKUP, "Profile regression", target)

        assert len(calls) == 1
        profile, folder = calls[0]["profile"], calls[0]["folder"]
        assert calls[0]["profile_exists"] and profile.parent == system
        assert not profile.is_relative_to(reports)
        assert len(str(profile)) < len(str(folder))
        assert not profile.exists() and not folder.exists() and not list(system.iterdir())
        assert target.read_bytes() == (previous if failure else calls[0]["rendered"])
        assert len(publications) == (0 if failure in ("renderer", "timeout") else 1)
        assert len(style_calls) == (
            1 if output == "odt" and failure not in ("renderer", "timeout") else 0
        )
