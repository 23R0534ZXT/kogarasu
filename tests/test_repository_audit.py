import csv
import hashlib
import io
import subprocess
import zipfile
from pathlib import Path

from scripts.audit.repository import inventory


def test_inventory_covers_only_committed_blobs_and_redacts_values(tmp_path: Path):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    submitted = b"Email: staff@example.invalid\n"
    (root / "notes.md").write_bytes(submitted)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("folder/example.txt", submitted)
    (root / "archive.zip").write_bytes(buffer.getvalue())
    (root / "read.py").write_text("import sqlite3\n")
    (root / "link").symlink_to("notes.md")
    git = ["git", "-C", str(root)]
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run(
        [
            *git,
            "-c",
            "user.name=Review",
            "-c",
            "user.email=review@example.invalid",
            "commit",
            "-qm",
            "Commit fixture",
        ],
        check=True,
    )
    (root / "notes.md").write_text("Working copy")
    (root / "untracked").write_text("Untracked")
    output = tmp_path / "coverage.csv"
    inventory(root, output)
    with output.open() as handle:
        rows = {row["path"]: row for row in csv.DictReader(handle)}
    assert set(rows) == {"notes.md", "archive.zip", "read.py", "link"}
    assert rows["notes.md"]["sha256"] == hashlib.sha256(submitted).hexdigest()
    assert rows["link"]["sha256"] == hashlib.sha256(b"notes.md").hexdigest()
    assert "email-like" in rows["notes.md"]["signals"]
    assert "members=1" in rows["archive.zip"]["format_checks"]
    assert "email-like" in rows["archive.zip"]["signals"]
    assert "python-ast" in rows["read.py"]["format_checks"]
    assert "staff@example" not in output.read_text()
    assert str(tmp_path) not in output.read_text()
