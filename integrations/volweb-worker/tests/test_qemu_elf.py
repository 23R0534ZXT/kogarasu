import json
import struct

import pytest

PSLIST = "volatility3.plugins.linux.pslist.PsList"
VMCOREINFO = "volatility3.plugins.linux.vmcoreinfo.VMCoreInfo"
CR0_PAGING = 0x80050033
CR4_LA48 = 0x750EF0
CR4_LA57 = 0x751EF0


def qemu_note(cr4, *, cr0=CR0_PAGING, owner=b"QEMU\0", version=1):
    descriptor = bytearray(440)
    struct.pack_into("<II", descriptor, 0, version, len(descriptor))
    struct.pack_into("<5Q", descriptor, 392, cr0, 0, 0, 0x1000, cr4)
    return struct.pack("<III", len(owner), len(descriptor), 0) + owner.ljust(8, b"\0") + descriptor


def elf_core(notes, *, machine=62, header_size=64):
    identify = b"\x7fELF\x02\x01\x01".ljust(16, b"\0")
    elf = struct.pack(
        "<16sHHIQQQIHHHHHH", identify, 4, machine, 1, 0, 64, 0, 0, header_size, 56, 2, 0, 0, 0
    )
    note_offset = 64 + 2 * 56
    note_header = struct.pack("<IIQQQQQQ", 4, 0, note_offset, 0, 0, len(notes), len(notes), 0)
    load = struct.pack("<IIQQQQQQ", 1, 0, note_offset + len(notes), 0, 0, 8, 8, 0)
    return elf + note_header + load + notes + bytes(8)


@pytest.mark.parametrize(
    ("data", "active"),
    [
        (elf_core(qemu_note(CR4_LA57)), True),
        (elf_core(qemu_note(CR4_LA57), header_size=8), True),
        (elf_core(qemu_note(CR4_LA57) + qemu_note(CR4_LA48, cr0=0)), True),
        (elf_core(qemu_note(CR4_LA48)), False),
        (elf_core(qemu_note(CR4_LA57) + qemu_note(CR4_LA48)), False),
        (elf_core(qemu_note(CR4_LA57, cr0=0)), False),
        (elf_core(qemu_note(CR4_LA57, owner=b"CORE\0")), False),
        (elf_core(qemu_note(CR4_LA57, version=2)), False),
        (elf_core(qemu_note(CR4_LA57), machine=183), False),
        (elf_core(qemu_note(CR4_LA57))[:-1], False),
        (elf_core(qemu_note(CR4_LA57) + b"incomplete"), False),
        (b"QEMU\0" + qemu_note(CR4_LA57), False),
    ],
)
def test_qemu_elf_only_reports_consistent_active_la57(tmp_path, data, active):
    from kogarasu_volweb_worker.qemu_elf import reports_five_level_paging

    source = tmp_path / "capture.data"
    source.write_bytes(data)
    assert reports_five_level_paging(source) is active


@pytest.mark.parametrize("cr4", (CR4_LA57, CR4_LA48))
def test_memory_run_blocks_virtual_analysis_only_with_la57(tmp_path, monkeypatch, cr4):
    from kogarasu_volweb_worker import __main__ as worker
    from kogarasu_volweb_worker import sandbox
    from volatility3.framework import renderers

    source = tmp_path / "capture.data"
    source.write_bytes(elf_core(qemu_note(cr4)))
    output = tmp_path / "results"
    run = worker.Request(source, "linux", [(PSLIST, {}), (VMCOREINFO, {})], (), "plugins", {})
    calls = []

    def restrict(*_args, **_kwargs):
        calls.append("restricted")

    def build_grid(_request, _plugin, identifier, *_args):
        calls.append(identifier)
        return renderers.TreeGrid([("Key", str)], iter([(0, ("OSRELEASE",))]))

    monkeypatch.setattr(sandbox, "restrict", restrict)
    monkeypatch.setattr(worker, "build_grid", build_grid)
    worker.run(run, output)

    manifest = json.loads((output / "manifest.json").read_text())
    pslist, vmcoreinfo = manifest["results"]
    if cr4 == CR4_LA57:
        assert calls == ["restricted", VMCOREINFO]
        assert pslist["status"] == "error"
        assert "five-level paging (LA57)" in pslist["error"]
        assert pslist.get("requires_symbols") is not True
        assert "file" not in pslist
    else:
        assert calls == ["restricted", PSLIST, VMCOREINFO]
        assert pslist["status"] == "complete"
        assert pslist["file"] == "result-0000.csv"
    assert vmcoreinfo["status"] == "complete"
    assert vmcoreinfo["file"] == "result-0001.csv"
