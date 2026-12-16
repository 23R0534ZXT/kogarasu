import json
import os

import pytest


def identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@pytest.mark.parametrize("replaced", (False, True))
def test_source_rule_checks_the_exact_open_landlock_descriptor(tmp_path, monkeypatch, replaced):
    from kogarasu_volweb_worker import sandbox

    capture = tmp_path / "input.raw"
    capture.write_bytes(b"checked")
    expected = identity(capture.stat())
    if replaced:
        other = tmp_path / "other.raw"
        other.write_bytes(b"unknown")
        other.replace(capture)

    real_fstat = os.fstat
    checked = []
    added = []
    enabled = []

    def track_fstat(fd):
        result = real_fstat(fd)
        checked.append((fd, identity(result)))
        return result

    class Kernel:
        def syscall(self, number, *args):
            if number == sandbox._CREATE_RULESET:
                return os.open(os.devnull, os.O_RDONLY)
            if number == sandbox._ADD_RULE:
                rule = args[2]._obj
                added.append((rule.parent_fd, rule.allowed_access))
                return 0
            assert number == sandbox._RESTRICT_SELF
            enabled.append(True)
            return 0

        def prctl(self, *_args):
            return 0

    monkeypatch.setattr(sandbox.ctypes, "CDLL", lambda *_args, **_kwargs: Kernel())
    monkeypatch.setattr(sandbox.os, "fstat", track_fstat)

    def activate():
        sandbox._restrict_filesystem({capture}, None, 3, verified_source=(capture, expected))

    if replaced:
        with pytest.raises(ValueError, match="capture.*identity.*changed"):
            activate()
        assert added == []
        assert enabled == []
    else:
        activate()
        [(fd, actual)] = checked
        assert actual == expected
        assert added == [(fd, sandbox._READ_FILE)]
        assert enabled == [True]
    [(fd, _)] = checked
    with pytest.raises(OSError):
        real_fstat(fd)


@pytest.mark.parametrize("command", ("run", "probe"))
@pytest.mark.parametrize("fingerprint", (None, (8, 9, 10, -1, 1_700_000_000_000_000_001)))
def test_capture_operations_forward_optional_identity(tmp_path, monkeypatch, command, fingerprint):
    from kogarasu_volweb_worker import __main__ as worker
    from kogarasu_volweb_worker import sandbox, symbols

    capture = tmp_path / "input.raw"
    capture.write_bytes(b"test")
    request = {
        "version": 1,
        "os": "windows",
        "source_path": str(capture),
        "plugins": [{"id": "volatility3.plugins.windows.pslist.PsList"}],
    }
    if fingerprint is not None:
        request["source_identity"] = list(fingerprint)
    output = tmp_path / "output"
    forwarded = []
    monkeypatch.setattr(
        sandbox,
        "restrict",
        lambda *_args, source_identity=None: forwarded.append(source_identity),
    )
    monkeypatch.setattr(worker.inventory, "runtime_registry", lambda: {})
    monkeypatch.setattr(worker, "configure_runtime", lambda *_args: None)
    monkeypatch.setattr(worker, "run_plugins", lambda *_args: None)
    monkeypatch.setattr(symbols, "probe_symbols", lambda *_args: {})

    if command == "run":
        path = tmp_path / "request.json"
        path.write_text(json.dumps(request))
        worker.run(worker.load_request(path), output)
    else:
        worker.run_symbol_operation("probe", request, output)
    assert forwarded == [fingerprint]


@pytest.mark.parametrize("command", ("run", "probe"))
@pytest.mark.parametrize("value", (None, [1, 2, 3, 4], [1, 2, 3, True, 5], [1, 2, 3, 4, "5"]))
def test_capture_operations_reject_malformed_identity(tmp_path, command, value):
    from kogarasu_volweb_worker import __main__ as worker

    capture = tmp_path / "input.raw"
    capture.touch()
    request = {
        "version": 1,
        "os": "windows",
        "source_path": str(capture),
        "plugins": [{"id": "volatility3.plugins.windows.pslist.PsList"}],
        "source_identity": value,
    }
    output = tmp_path / "output"
    with pytest.raises(ValueError, match="source_identity must be a list of five integers"):
        if command == "run":
            path = tmp_path / "request.json"
            path.write_text(json.dumps(request))
            worker.load_request(path)
        else:
            worker.run_symbol_operation("probe", request, output)
    assert not output.exists()
