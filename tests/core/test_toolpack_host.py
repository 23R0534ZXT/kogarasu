"""The tool pack must find a .NET host on Windows and on Linux.

The pack ships dotnet.exe for the desktop edition; the container runs the same
dll files through the distribution runtime. One branch, no change to the command
line: the tool, its arguments and its CSV stay identical.
"""

from pathlib import Path

import pytest

from fireblade.core import collection
from fireblade.core.collection import ToolPack


def _pack(tmp_path, host_name, tool="WxTCmd"):
    root = tmp_path
    (root / "dotnet").mkdir(parents=True)
    (root / "dotnet" / host_name).write_bytes(b"")
    (root / tool).mkdir()
    (root / tool / f"{tool}.dll").write_bytes(b"")
    return ToolPack(root)


def test_windows_uses_the_bundled_dotnet_exe(tmp_path, monkeypatch):
    monkeypatch.setattr(collection, "WINDOWS", True)
    pack = _pack(tmp_path, "dotnet.exe")
    command = pack.command("WxTCmd")
    assert command == [
        str(tmp_path / "dotnet" / "dotnet.exe"),
        str(tmp_path / "WxTCmd" / "WxTCmd.dll"),
    ]


def test_linux_uses_the_plain_dotnet_binary(tmp_path, monkeypatch):
    monkeypatch.setattr(collection, "WINDOWS", False)
    pack = _pack(tmp_path, "dotnet")
    command = pack.command("WxTCmd")
    assert command[0] == str(tmp_path / "dotnet" / "dotnet")


def test_arguments_are_the_same_on_both_platforms(tmp_path, monkeypatch):
    monkeypatch.setattr(collection, "WINDOWS", False)
    pack = _pack(tmp_path, "dotnet")
    args = pack.arguments("WxTCmd", "/data/x.db", "/data/out")
    assert args[2:-1] == ["-f", "/data/x.db", "--csv", "/data/out", "--temp"]
    assert Path(args[-1]) == Path("/data/out") / "sqlite-temp"


def test_a_missing_dll_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(collection, "WINDOWS", False)
    pack = _pack(tmp_path, "dotnet")
    (tmp_path / "WxTCmd" / "WxTCmd.dll").unlink()
    with pytest.raises(FileNotFoundError):
        pack.command("WxTCmd")
    assert pack.available("WxTCmd") is False


def test_hayabusa_binary_is_found_with_or_without_extension(tmp_path, monkeypatch):
    monkeypatch.setattr(collection, "WINDOWS", False)
    (tmp_path / "Hayabusa").mkdir(parents=True)
    binary = tmp_path / "Hayabusa" / "hayabusa"
    binary.write_bytes(b"")
    pack = ToolPack(tmp_path)
    assert pack.command("Hayabusa") == [str(binary)]


@pytest.mark.parametrize("tool", ["SQLECmd", "WxTCmd", "SrumECmd"])
def test_database_temporary_copies_belong_to_each_output_not_the_read_only_tool_pack(
    tmp_path, monkeypatch, tool
):
    monkeypatch.setattr(collection, "WINDOWS", False)
    pack = _pack(tmp_path / "installed-read-only", "dotnet", tool=tool)
    outputs = [tmp_path / "case" / "reader-a", tmp_path / "case" / "reader-b"]
    temporary = []
    for output in outputs:
        args = pack.arguments(tool, tmp_path / "evidence.sqlite", output)
        assert "--temp" in args, "The reader defaults to a shared Temp directory beside its DLL"
        work = Path(args[args.index("--temp") + 1])
        assert work.parent == output
        temporary.append(work)
    assert temporary[0] != temporary[1], "Parallel readers must not delete each other's copies"


def test_srum_in_deep_case_uses_short_private_workspace_and_reports_repair(tmp_path, monkeypatch):
    monkeypatch.setattr(collection, "WINDOWS", True)
    source = tmp_path / "SRUDB.dat"
    source.write_bytes(b"fixture database")
    pack = _pack(tmp_path / "pack", "dotnet.exe", "SrumECmd")
    outcome = tmp_path / ("deep" * 25) / "collection"
    short_parent = tmp_path / "tmp"
    short_parent.mkdir()
    monkeypatch.setattr(collection.tempfile, "tempdir", str(short_parent))
    scratch_dirs = []
    notice = "A copy was repaired with esentutl /p (what only the missing logs had is lost)"

    def read(command, cwd, log):
        scratch = Path(command[command.index("--temp") + 1])
        scratch_dirs.append(scratch)
        internal = scratch / ("SrumData-" + "0" * 32) / "nologs" / "SRUDB.INTEG.RAW"
        if len(str(internal).encode("utf-16-le")) >= 520:
            log.write_text("Error processing file! Message: Invalid API parameter.")
            return
        scratch.mkdir(exist_ok=True)
        (scratch / "unfinished-copy").write_bytes(b"private")
        log.write_text(notice)
        csv = Path(command[command.index("--csv") + 1]) / "SRUM.csv"
        csv.write_text("Id,BytesSent\n001,9012\n")

    monkeypatch.setattr(collection, "execute", read)
    result = collection.Collection(source, outcome, pack).parse()
    [document] = result["documents"]
    assert document["source"]["rows"] == 1
    [run] = result["files"][0]["runs"]
    assert run["status"] == "complete_with_warnings" and run["warnings"] == [notice]
    assert len(scratch_dirs) == 1 and not scratch_dirs[0].exists()
    assert source.read_bytes() == b"fixture database"
