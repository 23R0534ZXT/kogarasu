"""Ten real containers retain every CatScale branch and its evidence labels."""

import csv
import hashlib
import io
import os
import stat
import tarfile
import zipfile
from pathlib import Path

import pytest

from fireblade.core import archives, catscale, external_archives
from fireblade.core.collection import Collection, ToolPack
from fireblade.core.engine import Case
from fireblade.core.models import View

# The names deliberately disagree with the actual formats at levels 3, 4 and 5.
# An unknown compressed TAR has a separate, explicitly named decompression hop.
LAYERS = (
    ("zip", "collect.zip", ""),
    ("zip", "catscale_lab-20261102-1000.zip", ""),
    ("zip", "catscale_out/Logs/export/zip-named.tar", ""),
    ("tar", "catscale_out/Logs/export/tar-named.zip", ""),
    ("tar.gz", "catscale_out/Logs/export/compressed.blob", "compressed.blob.decompressed"),
    ("tar.gz", "catscale_out/Logs/export/ordinary.tar.gz", ""),
    ("zip", "catscale_out/Logs/export/unknown-zip.blob", ""),
    ("tar", "catscale_out/Logs/export/unknown-tar.blob", ""),
    ("tar", "catscale_out/Logs/export/ordinary.tar", ""),
    ("zip", "catscale_out/Logs/export/deepest.zip", ""),
)
NAMED_TARGZ_LAYERS = (("zip", "collect.zip", ""),) + tuple(
    ("tar.gz", f"catscale_out/Logs/export/wrapper-{level:02d}.tar.gz", "") for level in range(1, 11)
)
DISGUISED_TARGZ_LAYERS = (("zip", "collect.zip", ""),) + tuple(
    (
        "tar.gz",
        f"catscale_out/Logs/export/wrapper-{level:02d}.blob",
        f"wrapper-{level:02d}.blob.decompressed",
    )
    for level in range(1, 11)
)
LEAF = "catscale_out/Logs/lab-20261102-1000-auth.log"
LINE = b"Nov  2 10:00:00 lab sshd[614]: Reached the tenth archive\n"
BINARY = b"\x00ten-container-evidence\xff\n"
BINARY_NAME = "catscale_out/Misc/opaque.bin"
LINK_NAME = "catscale_out/Misc/recorded-link"
LINK_TARGET = "/never-follow-a-catscale-evidence-link"
RAR_FIXTURES = Path(__file__).parents[1] / "fixtures" / "rar"


def marker_name(level):
    return f"catscale_out/System_Info/lab-20261102-1000-branch-{level:02d}.txt"


def container_bytes(kind, entries, *, link=False):
    output = io.BytesIO()
    if kind == "zip":
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, value in entries:
                archive.writestr(name, value)
            if link:
                item = zipfile.ZipInfo(LINK_NAME)
                item.create_system = 3
                item.external_attr = (stat.S_IFLNK | 0o777) << 16
                archive.writestr(item, LINK_TARGET)
    else:
        with tarfile.open(fileobj=output, mode="w:gz" if kind == "tar.gz" else "w") as archive:
            for name, value in entries:
                item = tarfile.TarInfo(name)
                item.size = len(value)
                item.mtime = 1730541600
                archive.addfile(item, io.BytesIO(value))
            if link:
                item = tarfile.TarInfo(LINK_NAME)
                item.type = tarfile.SYMTYPE
                item.linkname = LINK_TARGET
                archive.addfile(item)
    return output.getvalue()


def ten_layer_fixture(root, *, rar=None, layers=LAYERS, include_link=True):
    """Use native encoders, with a marker beside the child in each wrapper."""
    root.mkdir()
    content = b""
    layers = layers if rar is None else (*layers[:-1], ("rar", "deepest.rar.blob", ""))
    for index in reversed(range(len(layers))):
        kind, _name, _decoded = layers[index]
        if kind == "rar":
            content = rar.read_bytes()
            continue
        entries = [(marker_name(index + 1), f"Depth: level-{index + 1:02d}\n".encode())]
        if index + 1 < len(layers):
            entries.append((layers[index + 1][1], content))
        else:
            entries.extend(((LEAF, LINE), (BINARY_NAME, BINARY)))
        content = container_bytes(kind, entries, link=include_link and index == len(layers) - 1)
    source = root / "collect.zip"
    source.write_bytes(content)
    return source, layers


def expected_paths(label, layers=LAYERS, *, start=0):
    """Independent fixture oracle: member ordinals are fixed by the encoder above."""
    dispositions, markers = [], []
    path = label
    for index in range(start, len(layers)):
        dispositions.append((path, "archive"))
        if decoded := layers[index][2]:
            path += "!/" + decoded
            dispositions.append((path, "archive"))
        if layers[index][0] == "rar":
            return dispositions, markers, path
        marker = path + "[entry 1]!/" + marker_name(index + 1)
        dispositions.append((marker, "complete"))
        markers.append((f"level-{index + 1:02d}", marker))
        if index + 1 < len(layers):
            path += "[entry 2]!/" + layers[index + 1][1]
    dispositions.extend(
        (
            (path + "[entry 2]!/" + LEAF, "complete"),
            (path + "[entry 3]!/" + BINARY_NAME, "inventoried"),
            (path + "[entry 4]!/" + LINK_NAME, "inventoried"),
        )
    )
    return dispositions, markers, path


def csv_rows(report):
    rows = []
    for output in report["outputs"]:
        with Path(output["csv"]).open(encoding="utf-8", newline="") as stream:
            rows.extend(csv.DictReader(stream))
    return rows


def case_rows(report):
    rows = []
    for document in report["documents"]:
        case = Case(document["path"])
        try:
            rows.extend(dict(zip(case.headers, row[1:])) for row in case.page(View()))
        finally:
            case.close()
    return rows


def assert_catscale_rows(rows, markers, deepest):
    system = [row for row in rows if row.get("Famille") == "Système"]
    assert sorted(
        (row["Clé"], row["Valeur"], row["Texte brut"], row["Source"]) for row in system
    ) == sorted(("Depth", value, "Depth: " + value, path) for value, path in markers)
    assert all(
        (
            row["Hôte"],
            row["Collecte"],
            row["Type"],
            row["Lecture"],
            row["Ligne"],
            row["Fin de ligne"],
        )
        == ("lab", "20261102-1000", "text", "Structured", "1", "1")
        for row in system
    )
    (log,) = [row for row in rows if row.get("Famille") == "Journaux et connexions"]
    assert (
        log["Hôte"],
        log["Collecte"],
        log["PID"],
        log["Horodatage"],
        log["Texte brut"],
        log["Source"],
    ) == (
        "lab",
        "20261102-1000",
        "614",
        "Nov  2 10:00:00",
        LINE.decode().rstrip("\n"),
        deepest + "[entry 2]!/" + LEAF,
    )
    metadata = {row["Type"]: row for row in rows if row.get("Lecture") == "Metadata"}
    assert set(metadata) == {"binary", "symlink"}
    assert (
        metadata["binary"]["Taille"],
        metadata["binary"]["SHA256"],
        metadata["binary"]["Source"],
    ) == (
        str(len(BINARY)),
        hashlib.sha256(BINARY).hexdigest(),
        deepest + "[entry 3]!/" + BINARY_NAME,
    )
    assert (metadata["symlink"]["Cible"], metadata["symlink"]["Source"]) == (
        LINK_TARGET,
        deepest + "[entry 4]!/" + LINK_NAME,
    )


@pytest.mark.parametrize(
    ("layers", "structured"),
    [(LAYERS, 11), (NAMED_TARGZ_LAYERS, 12), (DISGUISED_TARGZ_LAYERS, 12)],
    ids=["ten-mixed", "ten-targz-in-zip", "ten-disguised-targz-in-zip"],
)
def test_ten_archives_keep_all_side_markers_and_exact_leaf_records(tmp_path, layers, structured):
    source, layers = ten_layer_fixture(tmp_path / "collect", layers=layers)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    output = tmp_path / "parsed"
    output.mkdir()

    report = catscale.parse(source, output)

    dispositions, markers, deepest = expected_paths(str(source), layers)
    assert report["structured"] == structured and report["raw"] == 0 and report["inventoried"] == 2
    assert [(member["path"], member["status"]) for member in report["members"]] == dispositions
    assert report["warnings"] == []
    assert_catscale_rows(csv_rows(report), markers, deepest)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_collect_directory_keeps_deep_catscale_and_independent_native_csv(tmp_path):
    source, layers = ten_layer_fixture(tmp_path / "collect")
    native = source.parent / "independent.csv"
    native.write_bytes(b"Asset,Count\nIndependent,17\n")
    before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (source, native)}
    collection = Collection(source.parent, tmp_path / "results", ToolPack(tmp_path / "no-engines"))

    report = collection.parse()

    assert report["status"] == "complete"
    assert all(entry["status"] == "complete" for entry in report["files"])
    assert all(
        hashlib.sha256(path.read_bytes()).hexdigest() == digest for path, digest in before.items()
    )
    files = {entry["path"]: entry for entry in report["files"]}
    assert files[str(source)]["sha256"] == before[source]
    assert files[str(native)]["sha256"] == before[native]
    inner = next(entry for entry in report["files"] if entry.get("archive_member") == layers[1][1])
    assert inner["container"] == str(source) and inner["archive_depth"] == 1
    assert inner["label"] == "collect.zip!/" + layers[1][1]
    run = next(run for run in inner["runs"] if run.get("catscale"))
    dispositions, markers, deepest = expected_paths(inner["label"], layers, start=1)
    assert [
        (member["path"], member["status"]) for member in run["catscale"]["members"]
    ] == dispositions
    assert not run["catscale"]["warnings"]
    rows = case_rows(report)
    native_rows = [(row["Asset"], row["Count"]) for row in rows if "Asset" in row]
    assert native_rows == [("Independent", "17")]
    markers.insert(0, ("level-01", "collect.zip!/" + marker_name(1)))
    assert_catscale_rows(rows, markers, deepest)


def test_collect_directory_opens_ten_disguised_targz_and_keeps_native_csv(tmp_path):
    source, layers = ten_layer_fixture(
        tmp_path / "collect", layers=DISGUISED_TARGZ_LAYERS, include_link=False
    )
    native = source.parent / "independent.csv"
    native.write_bytes(b"Asset,Count\nIndependent,17\n")
    before = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (source, native)}

    report = Collection(
        source.parent, tmp_path / "results", ToolPack(tmp_path / "no-engines")
    ).parse()

    assert report["status"] == "complete"
    assert all(entry["status"] == "complete" for entry in report["files"])
    containers = sorted(
        (entry for entry in report["files"] if entry.get("kind") == "archive"),
        key=lambda entry: entry.get("archive_depth", 0),
    )
    assert [entry.get("archive_depth", 0) for entry in containers] == list(range(11))
    label = "collect.zip"
    markers = []
    for index, _layer in enumerate(layers):
        if index:
            label += "!/" + layers[index][1]
            assert containers[index]["archive_member"] == layers[index][1]
            assert containers[index]["label"] == label
            assert containers[index]["container"] == containers[index - 1]["path"]
        markers.append((f"level-{index + 1:02d}", label + "!/" + marker_name(index + 1)))
    rows = case_rows(report)
    assert sorted(
        (row["Clé"], row["Valeur"], row["Texte brut"], row["Source"])
        for row in rows
        if row.get("Famille") == "Système"
    ) == sorted(("Depth", value, "Depth: " + value, path) for value, path in markers)
    assert [
        (row["PID"], row["Texte brut"], row["Source"])
        for row in rows
        if row.get("Famille") == "Journaux et connexions"
    ] == [("614", LINE.decode().rstrip("\n"), label + "!/" + LEAF)]
    assert [(row["Asset"], row["Count"]) for row in rows if "Asset" in row] == [
        ("Independent", "17")
    ]
    (binary,) = [entry for entry in report["files"] if entry.get("archive_member") == BINARY_NAME]
    assert binary["sha256"] == hashlib.sha256(BINARY).hexdigest()
    assert binary["label"] == label + "!/" + BINARY_NAME
    files = {entry["path"]: entry for entry in report["files"]}
    assert all(files[str(path)]["sha256"] == digest for path, digest in before.items())
    assert all(
        hashlib.sha256(path.read_bytes()).hexdigest() == digest for path, digest in before.items()
    )


def test_deeper_archives_still_have_explicit_depth_dispositions_and_keep_siblings(tmp_path):
    content = container_bytes("zip", [("unreachable.txt", b"Depth: unreachable\n")])
    for level in reversed(range(catscale.MAX_DEPTH)):
        content = container_bytes(
            "zip",
            [
                (f"before-{level}.txt", b"Depth: before\n"),
                ("nested.zip", content),
                (f"after-{level}.txt", b"Depth: after\n"),
            ],
        )
    source = tmp_path / "catscale_bounded.zip"
    source.write_bytes(content)
    output = tmp_path / "parsed"
    output.mkdir()

    report = catscale.parse(source, output)

    assert report["structured"] == 2 * catscale.MAX_DEPTH
    unread = [
        member for member in report["members"] if member["status"] in catscale.UNREAD_STATUSES
    ]
    assert len(unread) == 1 and unread[0]["status"] == "error"
    assert "profondeur" in unread[0]["reason"]
    rows = csv_rows(report)
    assert [row["Valeur"] for row in rows].count("before") == catscale.MAX_DEPTH
    assert [row["Valeur"] for row in rows].count("after") == catscale.MAX_DEPTH
    assert "unreachable" not in " ".join(row["Texte brut"] for row in rows)
    assert report["warnings"]


@pytest.mark.parametrize("fixture", ["rar5-psw.rar", "rar5-hpsw.rar"])
def test_ten_layers_with_real_rar_preserve_physical_text_lines_and_fingerprints(tmp_path, fixture):
    if os.name != "posix" or not external_archives.available("rar"):
        pytest.skip("RAR Host decoder is not installed")

    def password(label, retry):
        assert not retry, f"Public RAR fixture credential was rejected: {label}"
        return b"password"

    rar = RAR_FIXTURES / fixture
    original_hash = hashlib.sha256(rar.read_bytes()).hexdigest()
    extracted, problems = archives.extract(rar, tmp_path / "reference", request_password=password)
    assert not problems and len(extracted) == 2
    payloads = {
        member.relative_to(tmp_path / "reference").as_posix(): member.read_bytes()
        for member in extracted
    }
    digest = "2eaebb4c18cdef7f20089f8a2fa3475bc59c2a193f66e2f1513609a4bef13e22"
    assert {
        name: (len(data), hashlib.sha256(data).hexdigest()) for name, data in payloads.items()
    } == {
        "stest1.txt": (2048, digest),
        "stest2.txt": (2048, digest),
    }
    assert all(
        data.decode("utf-8") == "".join(f"{number:03d}\n" for number in range(512))
        for data in payloads.values()
    )
    source, layers = ten_layer_fixture(tmp_path / "collect", rar=rar)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    output = tmp_path / "parsed"
    output.mkdir()

    report = catscale.parse(source, output, request_password=password)

    dispositions, markers, deepest = expected_paths(str(source), layers)
    assert report["structured"] == 9 and report["raw"] == 1024 and report["inventoried"] == 0
    assert len(report["warnings"]) == 1 and "1024 ligne(s)" in report["warnings"][0]
    assert "lecture brute" in report["warnings"][0]
    leaf_paths = [
        (name, deepest + f"[entry {ordinal}]!/" + name)
        for ordinal, name in enumerate(("stest1.txt", "stest2.txt"), 1)
    ]
    assert [(member["path"], member["status"]) for member in report["members"]] == dispositions + [
        (path, "complete") for _name, path in leaf_paths
    ]
    members = report["members"][len(dispositions) :]
    assert [(member["rows"], member["raw_rows"]) for member in members] == [(512, 512), (512, 512)]
    rows = csv_rows(report)
    assert len(rows) == 1033
    assert sorted(
        (row["Valeur"], row["Source"]) for row in rows if row.get("Clé") == "Depth"
    ) == sorted(markers)
    for name, path in leaf_paths:
        physical = [row for row in rows if row["Source"] == path]
        assert [
            (row["Ligne"], row["Fin de ligne"], row["Lecture"], row["Texte brut"])
            for row in physical
        ] == [
            (str(number), str(number), "Raw", text)
            for number, text in enumerate(payloads[name].decode("utf-8").splitlines(), 1)
        ]
        assert all(
            (row["Hôte"], row["Collecte"], row["Famille"], row["Type"])
            == ("lab", "20261102-1000", "Journaux et connexions", "logs")
            for row in physical
        )
        reconstructed = ("\n".join(row["Texte brut"] for row in physical) + "\n").encode("utf-8")
        assert reconstructed == payloads[name]
        assert (len(reconstructed), hashlib.sha256(reconstructed).hexdigest()) == (2048, digest)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    assert hashlib.sha256(rar.read_bytes()).hexdigest() == original_hash
