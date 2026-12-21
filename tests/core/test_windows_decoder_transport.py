"""Exercise native-pipe transport with real child processes and public fixture data."""

import os
import selectors
import subprocess
import sys
import tempfile
from types import SimpleNamespace

import pytest

from fireblade.core import external_archives
from fireblade.core.errors import OperationCancelled

PASSWORD = b"public-fixture-credential"


@pytest.fixture
def windows_transport(monkeypatch):
    children, spools = [], []
    real_popen = subprocess.Popen
    real_spool = tempfile.SpooledTemporaryFile
    real_selector = selectors.DefaultSelector

    def popen(*args, **kwargs):
        child = real_popen(*args, **kwargs)
        children.append(child)
        return child

    def spool(*args, **kwargs):
        result = real_spool(*args, **kwargs)
        spools.append(result)
        return result

    class SocketOnlySelector:
        def __init__(self):
            self.inner = real_selector()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            self.inner.close()

        def register(self, *args):
            return self.inner.register(*args)

        def get_map(self):
            return self.inner.get_map()

        def select(self, _timeout):
            raise OSError(10038, "Windows anonymous pipes are not sockets")

    # Keep real anonymous pipes, child I/O, threads, and spool lifecycle. Model
    # only Windows' unsupported select/killpg APIs on non-Windows test hosts.
    operating_system = {key: value for key, value in vars(os).items() if key != "killpg"}
    monkeypatch.setattr(
        external_archives, "os", SimpleNamespace(**(operating_system | {"name": "nt"}))
    )
    monkeypatch.setattr(
        external_archives,
        "subprocess",
        SimpleNamespace(
            **(
                vars(subprocess)
                | {"Popen": popen, "CREATE_NO_WINDOW": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
            )
        ),
    )
    monkeypatch.setattr(
        external_archives,
        "tempfile",
        SimpleNamespace(**(vars(tempfile) | {"SpooledTemporaryFile": spool})),
    )
    monkeypatch.setattr(
        external_archives,
        "selectors",
        SimpleNamespace(**(vars(selectors) | {"DefaultSelector": SocketOnlySelector})),
    )
    try:
        yield children, spools
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
            for stream in (child.stdin, child.stdout, child.stderr):
                if stream is not None and not stream.closed:
                    stream.close()
        for result in spools:
            result.close()


@pytest.mark.parametrize("input_kind", ["password", "bytes", "empty", "none"])
def test_generic_windows_command_preserves_stdin_isolated_home_and_bounded_stderr(
    tmp_path, windows_transport, monkeypatch, input_kind
):
    monkeypatch.setenv("UNRELATED_DEPLOYMENT_SECRET", "not-for-the-decoder")
    home = str(tmp_path / "private-home")
    source = (
        "import os,sys; "
        "sys.stderr.buffer.write(b'x'*70000); sys.stderr.buffer.flush(); "
        "data=sys.stdin.buffer.read(); "
        "assert 'UNRELATED_DEPLOYMENT_SECRET' not in os.environ; "
        "sys.stdout.buffer.write(os.environ['HOME'].encode()+b'\\0'+"
        "os.environ['GNUPGHOME'].encode()+b'\\0'+data)"
    )
    arguments = [sys.executable, "-c", source]
    options = (
        {"password": PASSWORD}
        if input_kind == "password"
        else {"input_data": b"raw\0identity\n"}
        if input_kind == "bytes"
        else {"input_data": b""}
        if input_kind == "empty"
        else {}
    )
    payload = (
        PASSWORD + b"\n"
        if input_kind == "password"
        else b"raw\0identity\n"
        if input_kind == "bytes"
        else b""
    )
    expected = home.encode() + b"\0" + home.encode() + b"\0" + payload

    status, diagnostic, output = external_archives._run(
        arguments, len(expected), lambda: None, home=home, **options
    )

    with output:
        assert status == 0 and output.read() == expected
    assert diagnostic == b"x" * 65536
    assert PASSWORD.decode() not in repr(arguments)
    assert all(child.poll() is not None for child in windows_transport[0])


@pytest.mark.parametrize("failure", ["limit", "cancel", "timeout"])
def test_windows_transport_retains_limits_cancellation_and_failure_cleanup(
    windows_transport, monkeypatch, failure
):
    command = [
        sys.executable,
        "-c",
        "import sys; sys.stdin.buffer.read(); sys.stdout.buffer.write(b'x'*512)",
    ]

    def check():
        if failure == "cancel":
            raise OperationCancelled()

    if failure == "timeout":
        monkeypatch.setattr(external_archives, "COMMAND_TIMEOUT", 0)
    error, message = (
        (OperationCancelled, None)
        if failure == "cancel"
        else (ValueError, "expansion limit" if failure == "limit" else "time limit")
    )
    with pytest.raises(error, match=message):
        external_archives._run(command, 1, check, PASSWORD)

    children, spools = windows_transport
    assert children and all(child.poll() is not None for child in children)
    assert spools and all(result.closed for result in spools)


@pytest.mark.parametrize(
    "mode",
    [
        {"age_fd": True},
        {"gpg_fd": True},
        {"gpg_fd": True, "input_data": b"private fixture identity"},
    ],
)
def test_windows_rejects_posix_only_separate_secret_descriptors_before_execution(
    windows_transport, monkeypatch, mode
):
    def execute(*_args, **_kwargs):
        pytest.fail("Unsupported separate-descriptor mode must not execute a child")

    monkeypatch.setattr(external_archives.subprocess, "Popen", execute)
    with pytest.raises(ValueError, match="separate.*descriptor.*Windows"):
        external_archives._run([sys.executable, "-c", "pass"], 10, lambda: None, PASSWORD, **mode)
    assert all(result.closed for result in windows_transport[1])
