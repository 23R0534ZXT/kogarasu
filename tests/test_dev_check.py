import tempfile
from pathlib import Path

from scripts import dev_check


def test_full_dev_check_uses_only_its_own_temporary_directory(tmp_path, monkeypatch):
    # Pytest runs belonging to other checkouts must survive this developer command.
    unrelated = tmp_path / "pytest-of-other-checkout"
    unrelated.mkdir()
    (unrelated / "keep.txt").write_text("other test run", encoding="utf-8")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    workspaces = []

    def capture_run(command, *, env):
        assert env["QT_QPA_PLATFORM"] == "offscreen"
        option = next(arg for arg in command if arg.startswith("--basetemp="))
        work = Path(option.split("=", 1)[1])
        assert work.parent.parent == tmp_path
        assert work.parent.is_dir()
        workspaces.append(work.parent)

    monkeypatch.setattr(dev_check, "run", capture_run)
    dev_check.check_tests("offscreen")
    assert unrelated.is_dir()
    assert (unrelated / "keep.txt").read_text(encoding="utf-8") == "other test run"
    assert len(workspaces) == 1
    assert not workspaces[0].exists()
