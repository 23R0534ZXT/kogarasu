import os
import subprocess
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

WORKER_SOURCE = Path(__file__).resolve().parents[1] / "integrations/volweb-worker/src"


def sandbox_module():
    location = WORKER_SOURCE / "kogarasu_volweb_worker/sandbox.py"
    spec = spec_from_file_location("memory_worker_sandbox", location)
    assert spec and spec.loader
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.skipif(sys.platform != "linux", reason="The Host worker targets Linux")
def test_worker_reads_its_dump_and_symbols_and_denies_another_cases_data_and_network(tmp_path):
    if sandbox_module().landlock_abi() < 3:
        pytest.skip("This kernel or container profile does not expose Landlock ABI 3")
    dump = tmp_path / "acquisition.raw"
    dump.write_bytes(b"acquired memory")
    symbols = tmp_path / "symbols"
    symbols.mkdir()
    (symbols / "kernel.json").write_text("symbol data")
    unrelated = tmp_path / "another-case"
    unrelated.mkdir()
    secret = unrelated / "evidence.raw"
    secret.write_bytes(b"an unrelated acquisition")
    output = tmp_path / "output"
    output.mkdir()

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
from pathlib import Path
import resource
import socket
import sys

from kogarasu_volweb_worker.sandbox import restrict

dump, output, symbols, secret = map(Path, sys.argv[1:])
restrict(dump, output, (symbols,))
assert dump.read_bytes() == b"acquired memory"
assert (symbols / "kernel.json").read_text() == "symbol data"
(output / "temp").write_text("result")
(output / "temp").replace(output / "complete")
assert resource.getrlimit(resource.RLIMIT_CORE) == (0, 0)
def denied(action):
    try:
        action()
    except PermissionError:
        return
    raise AssertionError("the sandbox unexpectedly allowed the operation")

denied(secret.read_bytes)
denied(lambda: dump.write_bytes(b"changed"))
denied(lambda: (symbols / "kernel.json").write_text("changed"))
denied(lambda: socket.socket(socket.AF_INET, socket.SOCK_STREAM))
denied(lambda: socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
""",
            str(dump),
            str(output),
            str(symbols),
            str(secret),
        ],
        env=dict(os.environ, PYTHONPATH=str(WORKER_SOURCE)),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert (output / "complete").read_text() == "result"
    assert dump.read_bytes() == b"acquired memory"


@pytest.mark.skipif(sys.platform != "linux", reason="The Host worker targets Linux")
def test_worker_fails_closed_when_landlock_is_inaccessible(tmp_path, monkeypatch):
    sandbox = sandbox_module()
    dump = tmp_path / "acquisition.raw"
    dump.touch()
    output = tmp_path / "output"
    output.mkdir()
    monkeypatch.setattr(sandbox, "landlock_abi", lambda: 0)
    with pytest.raises(RuntimeError, match="requires Linux Landlock ABI 3"):
        sandbox.restrict(dump, output, ())
    with pytest.raises(RuntimeError, match="requires Linux Landlock ABI 3"):
        sandbox.restrict_validation()
    assert not list(output.iterdir())


@pytest.mark.skipif(sys.platform != "linux", reason="The Host worker targets Linux")
def test_seccomp_layer_blocks_network_and_leaves_result_io_available(tmp_path):
    unrelated = tmp_path / "other-case.raw"
    unrelated.touch(mode=0o600)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
from pathlib import Path
import socket
import sys

from kogarasu_volweb_worker.sandbox import _restrict_syscalls, _seccomp_library

_restrict_syscalls(_seccomp_library())
for family in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX):
    try:
        socket.socket(family, socket.SOCK_STREAM)
    except PermissionError:
        continue
    raise AssertionError(f"socket family {family} was not blocked")
try:
    Path(sys.argv[2]).chmod(0)
except PermissionError:
    pass
else:
    raise AssertionError("the worker was allowed to change unrelated file permissions")
Path(sys.argv[1]).write_text("result persisted")
""",
            str(tmp_path / "result"),
            str(unrelated),
        ],
        env=dict(os.environ, PYTHONPATH=str(WORKER_SOURCE)),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "result").read_text() == "result persisted"
    assert unrelated.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(sys.platform != "linux", reason="The Host worker targets Linux")
def test_worker_refuses_to_make_its_dump_writable_through_the_output_tree(tmp_path):
    dump = tmp_path / "acquisition.raw"
    dump.touch()
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
from pathlib import Path
import sys

from kogarasu_volweb_worker.sandbox import restrict

dump, output = map(Path, sys.argv[1:])
try:
    restrict(dump, output, ())
except ValueError:
    pass
else:
    raise AssertionError("the sandbox accepted a writable evidence file")
""",
            str(dump),
            str(tmp_path),
        ],
        env=dict(os.environ, PYTHONPATH=str(WORKER_SOURCE)),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
