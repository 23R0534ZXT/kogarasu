import base64
import json
import struct
from uuid import UUID

import pytest
from test_worker import PSLIST, cli

GUID = UUID("00112233-4455-6677-8899-aabbccddeeff")


def test_probe_retains_exact_linux_banner_and_deduplicates_markers(tmp_path):
    from kogarasu_volweb_worker.symbols import probe_symbols

    banner = b"Linux version 6.8.12-test (build@lab) #1 SMP\n\0"
    image = tmp_path / "memory.data"
    image.write_bytes(b"xx" + banner + b"\0" * 8 + banner)

    result = probe_symbols(image, "linux", 4096)

    assert result["status"] == "identified"
    assert result["os"] == "linux"
    assert result["hints"] == [
        {
            "kind": "linux-banner",
            "banner": "Linux version 6.8.12-test (build@lab) #1 SMP",
            "banner_b64": base64.b64encode(banner).decode("ascii"),
        }
    ]


def test_probe_decodes_windows_kernel_guid_and_age(tmp_path):
    from kogarasu_volweb_worker.symbols import probe_symbols

    image = tmp_path / "memory.data"
    image.write_bytes(
        b"test"
        + b"RSDS"
        + GUID.bytes_le
        + struct.pack("<I", 12)
        + b"notepad.pdb\0"
        + b"RSDS"
        + GUID.bytes_le
        + struct.pack("<I", 12)
        + b"ntkrnlmp.pdb\0"
    )

    result = probe_symbols(image, "windows", 4096)

    assert result["status"] == "identified"
    assert result["hints"] == [
        {
            "kind": "windows-pdb",
            "database": "ntkrnlmp.pdb",
            "guid": "00112233445566778899AABBCCDDEEFF",
            "age": 12,
        }
    ]


def test_probe_reports_conflicting_markers_without_arbitrarily_choosing_one(tmp_path):
    from kogarasu_volweb_worker.symbols import probe_symbols

    image = tmp_path / "memory.data"
    image.write_bytes(
        b"Linux version 6.1.1 (build@lab) #1\n\0Linux version 6.1.2 (build@lab) #1\n\0"
    )

    result = probe_symbols(image, "linux", 4096)

    assert result["status"] == "ambiguous"
    assert len(result["hints"]) == 2


def test_probe_budget_does_not_report_a_truncated_marker(tmp_path):
    from kogarasu_volweb_worker.symbols import probe_symbols

    image = tmp_path / "memory.data"
    image.write_bytes(b"x" * 32 + b"Linux version 6.1.1 (build@lab) #1\n\0")

    result = probe_symbols(image, "linux", 54)

    assert result["status"] == "not_found"
    assert result["hints"] == []
    assert result["scan_complete"] is False


def test_probe_cli_fails_closed_or_publishes_manifest(tmp_path):
    from kogarasu_volweb_worker.sandbox import landlock_abi

    image = tmp_path / "memory.data"
    image.write_bytes(b"Linux version 6.1.1 (build@lab) #1\n\0")
    request = tmp_path / "probe.json"
    request.write_text(json.dumps({"version": 1, "os": "linux", "source_path": str(image)}))
    output = tmp_path / "probe"
    result = cli("probe", "--request", request, "--output", output)

    if landlock_abi() < 3:
        assert result.returncode == 2
        assert "Landlock ABI 3" in result.stderr
        assert not (output / "manifest.json").exists()
    else:
        assert result.returncode == 0, result.stderr
        value = json.loads((output / "manifest.json").read_text())
        assert value["status"] == "identified"
        assert value["hints"][0]["kind"] == "linux-banner"


def test_invalid_pdb_identity_is_rejected_before_conversion(tmp_path):
    image = tmp_path / "pdb"
    image.write_bytes(b"not a pdb")
    request = tmp_path / "pdb.json"
    request.write_text(
        json.dumps(
            {
                "version": 1,
                "source_path": str(image),
                "hint": {
                    "kind": "windows-pdb",
                    "database": "../ntkrnlmp.pdb",
                    "guid": "00112233445566778899AABBCCDDEEFF",
                    "age": 12,
                },
            }
        )
    )
    output = tmp_path / "pdb-output"
    result = cli("convert-pdb", "--request", request, "--output", output)

    assert result.returncode == 2
    assert "database" in result.stderr.lower()
    assert not output.exists()


def test_analysis_reports_unavailable_symbol_requirements_as_structured_fields(tmp_path):
    from kogarasu_volweb_worker.__main__ import Request, configure_runtime, run_item

    source = tmp_path / "capture.raw"
    source.write_bytes(bytes(1024 * 1024))
    output, cache = tmp_path / "result", tmp_path / "cache"
    output.mkdir()
    cache.mkdir()
    configure_runtime(cache)
    request = Request(source, "windows", [], (), "plugins", {})
    result = run_item(request, PSLIST, {}, output, cache, 0, (0, 100, 1024), [])

    assert result["status"] == "error"
    assert result["requires_symbols"] is True
    assert any("symbol_table_name" in path for path in result["requirements"])


def test_pdb_metadata_rejects_mismatched_age():
    from kogarasu_volweb_worker.symbols import verify_pdb_identity

    expected = {
        "kind": "windows-pdb",
        "database": "ntkrnlmp.pdb",
        "guid": "00112233445566778899AABBCCDDEEFF",
        "age": 12,
    }
    data = {
        "metadata": {
            "windows": {
                "pdb": {
                    "GUID": expected["guid"],
                    "age": 13,
                    "database": expected["database"],
                }
            }
        }
    }

    with pytest.raises(ValueError, match="GUID.*age"):
        verify_pdb_identity(data, expected)


def test_pdb_metadata_accepts_native_volatility_integer_age():
    from kogarasu_volweb_worker.symbols import verify_pdb_identity

    class NativeInteger(int):
        pass

    expected = {
        "kind": "windows-pdb",
        "database": "ntkrnlmp.pdb",
        "guid": "00112233445566778899AABBCCDDEEFF",
        "age": 12,
    }
    data = {
        "metadata": {
            "windows": {
                "pdb": {
                    "GUID": expected["guid"],
                    "age": NativeInteger(12),
                    "database": expected["database"],
                }
            }
        }
    }
    verify_pdb_identity(data, expected)


def test_unreadable_pdb_does_not_publish_converted_symbols(tmp_path):
    from kogarasu_volweb_worker.symbols import convert_pdb

    fixture = tmp_path / "fixture.pdb"
    fixture.write_bytes(b"not an MSF container")
    output = tmp_path / "output"
    output.mkdir()
    hint = {
        "kind": "windows-pdb",
        "database": "ntkrnlmp.pdb",
        "guid": "00112233445566778899AABBCCDDEEFF",
        "age": 12,
    }

    with pytest.raises(ValueError, match="Unable to convert local PDB"):
        convert_pdb(fixture, hint, output)
    assert not list(output.iterdir())


def test_preferred_symbol_must_be_contained_by_a_declared_symbol_directory(tmp_path):
    from kogarasu_volweb_worker.__main__ import load_request

    capture = tmp_path / "capture.raw"
    capture.touch()
    root = tmp_path / "symbols"
    root.mkdir()
    preferred = tmp_path / "outside.json"
    preferred.write_text("{}")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "version": 1,
                "source_path": str(capture),
                "os": "windows",
                "plugins": [{"id": PSLIST, "parameters": {}}],
                "symbol_paths": [str(root)],
                "preferred_symbol": str(preferred),
            }
        )
    )

    with pytest.raises(ValueError, match="preferred_symbol.*symbol_paths"):
        load_request(request)


def test_analysis_prioritizes_selected_isf_in_native_cache_and_keeps_other_pdbs(tmp_path):
    from kogarasu_volweb_worker.__main__ import configure_runtime, load_request, run_item
    from volatility3.framework import constants
    from volatility3.framework.automagic.symbol_cache import SqliteCache, WindowsIdentifier

    root, cache, output = (tmp_path / name for name in ("symbols", "cache", "out"))
    for folder in (root, cache, output):
        folder.mkdir()
    windows = root / "windows"
    windows.mkdir()
    preferred, duplicate, tcpip = (
        windows / name for name in ("preferred.json", "other.json", "tcpip.json")
    )
    for path, database, guid in (
        (preferred, "ntkrnlmp.pdb", "00112233445566778899AABBCCDDEEFF"),
        (duplicate, "ntkrnlmp.pdb", "00112233445566778899AABBCCDDEEFF"),
        (tcpip, "tcpip.pdb", "10112233445566778899AABBCCDDEEFF"),
    ):
        path.write_text(
            json.dumps(
                {
                    "metadata": {
                        "windows": {"pdb": {"GUID": guid, "age": 1, "database": database}}
                    },
                }
            )
        )

    source = tmp_path / "capture.raw"
    source.write_bytes(bytes(1024 * 1024))
    request_file = tmp_path / "request.json"
    request_file.write_text(
        json.dumps(
            {
                "version": 1,
                "source_path": str(source),
                "os": "windows",
                "plugins": [{"id": PSLIST, "parameters": {}}],
                "symbol_paths": [str(root)],
                "preferred_symbol": str(preferred),
            }
        )
    )
    request = load_request(request_file)
    configure_runtime(cache, request.symbols)

    result = run_item(request, PSLIST, {}, output, cache, 0, (0, 100, 1024), [])
    assert result["status"] == "error"
    assert result["requires_symbols"] is True
    identifiers = SqliteCache(str(cache / constants.IDENTIFIERS_FILENAME))
    kernel_id = WindowsIdentifier.generate("ntkrnlmp.pdb", "00112233445566778899AABBCCDDEEFF", 1)
    tcpip_id = WindowsIdentifier.generate("tcpip.pdb", "10112233445566778899AABBCCDDEEFF", 1)
    assert identifiers.find_location(kernel_id, "windows") == preferred.as_uri()
    assert identifiers.find_location(tcpip_id, "windows") == tcpip.as_uri()
    assert identifiers.get_identifier(duplicate.as_uri()) is None
    assert duplicate.is_file()
