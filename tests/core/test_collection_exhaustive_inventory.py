"""A collection must account for every entry of the tree, whatever its shape.

The promise made to the examiner is simple: whatever the folder looks like, every
file inside is seen, and each one ends up either analysed or listed with a reason.
These tests encode that promise as an invariant, not as a sample of happy paths:
they build a mixed benign evidence tree and compare the report with the tree that
was actually created.

If a future change starts dropping files silently, or leaves an entry pending,
these tests fail before any examiner notices.
"""

import json
import os
from pathlib import Path

import pytest

from fireblade.core.collection import Collection, ToolPack
from fireblade.core.engine import Case
from fireblade.core.models import View
from fireblade.core.settings import Settings

TERMINAL = {"complete", "unsupported", "skipped", "error", "attention", "duplicate", "companion"}


# --------------------------------------------------------------------------- setup


def make_pack(tmp_path):
    pack = tmp_path / "pack"
    (pack / "EvtxECmd").mkdir(parents=True, exist_ok=True)
    (pack / "EvtxECmd" / "EvtxECmd.dll").touch()
    (pack / "dotnet").mkdir(exist_ok=True)
    (pack / "dotnet" / ("dotnet.exe" if os.name == "nt" else "dotnet")).touch()
    return ToolPack(pack)


def fake_execute(command, cwd, log, timeout=3600):
    """Only the external engine is doubled; exercise the EVTX -f/--csv contract.

    The synthetic signature below is not a structurally valid EVTX and this
    stub does not qualify its binary decoder. Every other import step is real.
    """
    source = Path(command[command.index("-f") + 1])
    destination = Path(command[command.index("--csv") + 1])
    assert Path(command[1]).name == "EvtxECmd.dll"
    assert source.name == "Security.evtx" and source.is_file()
    assert Path(cwd).name == "EvtxECmd"
    Path(log).write_text("Reader completed")
    (destination / "events.csv").write_text("RecordID,Marker\n12,synthetic-event-from-reader\n")


def analysis_rows(report, source):
    """Read the persisted analysis and return independent field values."""
    document = next(doc for doc in report["documents"] if doc["source"]["path"] == str(source))
    case = Case(document["path"])
    try:
        return case.headers, case.page(View())
    finally:
        case.close()


def assert_evtx_read(report, source):
    entry = next(item for item in report["files"] if item["path"] == str(source))
    assert entry["status"] == "complete"
    assert entry["tools"] == ["EvtxECmd"]
    assert len(entry["runs"]) == 1 and entry["runs"][0]["status"] == "complete"
    headers, rows = analysis_rows(report, source)
    assert len(rows) == 1
    row = dict(zip(headers, rows[0][1:]))
    assert row["RecordID"] == "12"
    assert row["Marker"] == "synthetic-event-from-reader"


def mixed_tree(root):
    """Create a tree the way a seized disk looks, and return the regular files made.

    Only regular files that must be inventoried are returned; links and special
    entries are checked separately because they are reported, not parsed.
    """
    created = []

    def write(relative, payload=b"x"):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        created.append(path)
        return path

    write("Security.evtx", b"ElfFile\0" + b"\0" * 48)  # external boundary stub
    write("data.csv", b"User,Value\nalice,001\n")  # native CSV
    write("notes.txt", b"rien a voir avec du forensic")  # unsupported by design
    write("rapport.pdf", b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")  # unsupported, binary
    write("page.html", b"<html><body>bonjour</body></html>")  # unsupported, text
    write("empty.bin", b"")  # zero byte
    write("binary.dat", bytes(range(256)))  # opaque bytes
    write("export cp1252.csv", "User;Ville\nanne;Orl\xe9ans\n".encode("cp1252"))  # non UTF-8 CSV
    write("accents/éléphant.log", b"2026-11-14 host sshd[1]: ok\n")
    write("espaces et accents/dossier été/sous-sol/fichier final.txt", b"texte")
    write("深度/子目录/note.txt", "深层".encode())  # non-latin names
    for index in range(40):
        write(f"nombres/fichier-{index:03d}.txt", b"x")
    write("var/log/syslog", b"Nov 14 07:00:01 host cron[9]: ok\n")
    write("var/log/kern.log", b"Nov 14 07:00:02 host kernel: ok\n")
    write("var/log/journal/broken.journal", b"incomplete ordinary journal transfer")
    return created


def tree_links(root):
    """Create links that must be reported and never followed."""
    made = []
    for relative, target, is_dir in (("loop", ".", True), ("attached.csv", "data.csv", False)):
        path = root / relative
        try:
            path.symlink_to((root / target) if target != "." else root, target_is_directory=is_dir)
        except (OSError, NotImplementedError):
            continue
        made.append(path)
    return made


# --------------------------------------------------------------------------- tests


@pytest.mark.parametrize("host", [False, True], ids=["desktop", "host"])
def test_every_regular_file_and_link_is_accounted_for_exactly_once(tmp_path, monkeypatch, host):
    root = tmp_path / "evidence"
    root.mkdir()
    created = mixed_tree(root)
    links = tree_links(root)
    original = {path: path.read_bytes() for path in created}
    calls = []

    def execute(command, cwd, log, timeout=3600):
        fake_execute(command, cwd, log, timeout)
        calls.append(Path(command[command.index("-f") + 1]))

    monkeypatch.setattr("fireblade.core.collection.execute", execute)
    collection = Collection(
        root, tmp_path / "work", make_pack(tmp_path), settings=Settings(threads=1)
    )
    collection.read_everything = host
    report = collection.parse()

    def key(path):
        # Deliberately no resolve(): a link must stay distinct from its target,
        # otherwise the test hides a link that was silently followed.
        return os.path.normcase(os.path.abspath(str(path)))

    expected = {key(path) for path in [*created, *links]}
    if host:
        expected.add(key(collection.output / "results/inventory/Files inventory.csv"))
    reported = [key(entry["path"]) for entry in report["files"]]
    assert len(reported) == len(set(reported))
    assert set(reported) == expected
    assert report["status"] == "complete"
    assert {entry["status"] for entry in report["files"]} <= TERMINAL
    for entry in report["files"]:
        if entry["status"] not in ("complete", "companion"):
            assert entry.get("reason") or entry.get("error"), entry
    by_path = {key(entry["path"]): entry for entry in report["files"]}
    for link in links:
        assert by_path[key(link)]["status"] == "skipped"

    # A fake engine that never ran cannot satisfy this merely by returning a
    # terminal failure: verify its persisted sentinel and a native CSV value.
    assert calls == [root / "Security.evtx"]
    assert_evtx_read(report, root / "Security.evtx")
    headers, rows = analysis_rows(report, root / "data.csv")
    assert headers == ["User", "Value"]
    assert rows == [(1, "alice", "001")]
    assert {path: path.read_bytes() for path in created} == original


@pytest.mark.parametrize("host", [False, True], ids=["desktop", "host"])
@pytest.mark.parametrize("name", ["unreadable.txt", "unreadable.tar"])
def test_pre_reader_io_failure_accounts_for_file_and_neighbors(tmp_path, monkeypatch, host, name):
    root = tmp_path / "evidence"
    root.mkdir()
    security, csv_source, bad = root / "Security.evtx", root / "data.csv", root / name
    security.write_bytes(b"ElfFile\0" + b"\0" * 48)
    csv_source.write_text("User,Value\nalice,001\n")
    bad.write_text("ordinary unavailable source")
    links = tree_links(root)
    original = Path.open

    def open_file(path, *args, **kwargs):
        if path == bad:
            raise PermissionError("qualification: file unavailable")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_file)
    monkeypatch.setattr("fireblade.core.collection.execute", fake_execute)
    work = Collection(root, tmp_path / "work", make_pack(tmp_path), settings=Settings(threads=1))
    work.read_everything = host
    report = work.parse()
    entries = {entry["path"]: entry for entry in report["files"]}
    assert set(entries) == {str(path) for path in [security, csv_source, bad, *links]}
    assert set(entry["status"] for entry in entries.values()) <= TERMINAL
    assert entries[str(bad)]["status"] in ("attention", "error")
    assert "file unavailable" in (entries[str(bad)].get("reason") or entries[str(bad)].get("error"))
    assert all(entries[str(link)]["status"] == "skipped" for link in links)
    assert_evtx_read(report, security)
    assert analysis_rows(report, csv_source)[1] == [(1, "alice", "001")]
    assert Collection.reopen(work.output, work.pack).report["files"] == report["files"]


def test_unrecognised_files_are_listed_with_a_reason_not_parsed(tmp_path, monkeypatch):
    root = tmp_path / "evidence"
    root.mkdir()
    mixed_tree(root)
    monkeypatch.setattr("fireblade.core.collection.execute", fake_execute)

    report = Collection(root, tmp_path / "work", make_pack(tmp_path)).parse()
    by_name = {Path(entry["path"]).name: entry for entry in report["files"]}

    for name in ("rapport.pdf", "page.html", "notes.txt", "empty.bin", "binary.dat"):
        entry = by_name[name]
        assert entry["status"] == "unsupported", (
            f"{name} devrait être écarté, état {entry['status']}"
        )
        assert entry["tools"] == [], f"{name} ne doit être confié à aucun lecteur"
        assert entry["path"], f"{name} doit rester consultable dans le bilan"
        assert entry.get("reason") or entry.get("error")

    assert_evtx_read(report, root / "Security.evtx")


def test_unicode_names_and_deep_paths_survive_the_inventory(tmp_path, monkeypatch):
    root = tmp_path / "evidence"
    root.mkdir()
    mixed_tree(root)
    monkeypatch.setattr("fireblade.core.collection.execute", fake_execute)

    report = Collection(root, tmp_path / "work", make_pack(tmp_path)).parse()
    paths = [entry["path"] for entry in report["files"]]

    assert any("éléphant.log" in path for path in paths)
    assert any("fichier final.txt" in path for path in paths)
    assert any("子目录" in path for path in paths)
    assert any("export cp1252.csv" in path for path in paths)
    # The persisted report must stay readable: a collection is reopened later.
    payload = json.dumps(report, ensure_ascii=False)
    assert "éléphant.log" in payload and "子目录" in payload


def test_report_survives_a_reopen_with_the_same_file_count(tmp_path, monkeypatch):
    root = tmp_path / "evidence"
    root.mkdir()
    created = mixed_tree(root)
    monkeypatch.setattr("fireblade.core.collection.execute", fake_execute)

    work = tmp_path / "work"
    first = Collection(root, work, make_pack(tmp_path)).parse()
    second = Collection.reopen(work, make_pack(tmp_path)).report
    assert second["files"] == first["files"]
    assert {item["path"] for item in second["files"]} == {str(path) for path in created}
