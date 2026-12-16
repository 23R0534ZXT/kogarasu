import csv
from types import SimpleNamespace

from kogarasu_volweb_worker.__main__ import Request, run_item
from kogarasu_volweb_worker.catalog import PREFIX, catalog
from pytest import fail, fixture, mark

PATH_EXTRACTION = PREFIX + "linux.pagecache.InodePagesByPath"
PHYSICAL_EXTRACTION = PREFIX + "windows.dumpfiles.DumpFilesPhysical"
VIRTUAL_EXTRACTION = PREFIX + "windows.dumpfiles.DumpFiles"
INODE_EXTRACTION = PREFIX + "linux.pagecache.InodePages"
RECOVER_FILESYSTEM = PREFIX + "linux.pagecache.RecoverFs"
LINUX_MAPS = PREFIX + "linux.proc.Maps"


def test_catalog_exposes_single_exact_linux_path_and_windows_physical_address():
    for family, selector, implementation, field in (
        ("linux", PATH_EXTRACTION, INODE_EXTRACTION, "find"),
        ("windows", PHYSICAL_EXTRACTION, VIRTUAL_EXTRACTION, "physaddr"),
    ):
        entry = next(plugin for plugin in catalog(family) if plugin["id"] == selector)
        assert entry["available"] is True
        assert entry["analysis_available"] is False
        assert entry["implementation_id"] == implementation
        assert entry["extraction"]["required"] == [field]
        assert list(entry["extraction"]["parameters"]) == [field]
    recover = next(plugin for plugin in catalog("linux") if plugin["id"] == RECOVER_FILESYSTEM)
    assert recover["available"] is False
    assert recover["extraction"] is None


@fixture
def synthetic_maps(monkeypatch):
    from volatility3.framework import automagic, plugins
    from volatility3.framework.layers.physical import BufferDataLayer
    from volatility3.framework.objects import utility
    from volatility3.plugins.linux.proc import Maps
    from volatility3.plugins.linux.pslist import PsList

    def task(pid):
        return SimpleNamespace(
            pid=pid,
            comm=f"proc-{pid}",
            mm=SimpleNamespace(is_readable=lambda: True, get_vma_iter=lambda: iter(regions)),
            add_process_layer=lambda: "vma_buffer",
        )

    def area(start, end):
        inode = SimpleNamespace(i_ino=1, i_sb=SimpleNamespace(major=8, minor=1))
        return SimpleNamespace(
            vol=SimpleNamespace(offset=start),
            vm_start=start,
            vm_end=end,
            vm_file=SimpleNamespace(get_dentry=lambda: SimpleNamespace(d_inode=inode)),
            get_protection=lambda: "r-xp",
            get_page_offset=lambda: 0,
            get_name=lambda *_: "/bin/fixture",
        )

    tasks = [task(1), task(2)]
    regions = [area(0x1000, 0x1010), area(0x1010, 0x1020)]
    monkeypatch.setattr(Maps, "unsatisfied", lambda *_: {})
    monkeypatch.setattr(
        PsList,
        "list_tasks",
        lambda *_args, filter_func: (process for process in tasks if not filter_func(process)),
    )
    monkeypatch.setattr(utility, "array_to_string", lambda text: text)

    def construct(context, _automagics, plugin, _config_path, _progress, handler):
        memory = b"\x00" * 0x1000 + b"A" * 16 + b"B" * 16
        context.layers.add_layer(BufferDataLayer(context, "fixture", "vma_buffer", memory))
        context.config["plugins.Maps.kernel"] = "kernel"
        constructed = plugin(context, "plugins.Maps")
        constructed.set_open_method(handler)
        return constructed

    monkeypatch.setattr(automagic, "available", lambda _: [])
    monkeypatch.setattr(plugins, "construct_plugin", construct)
    return Maps


def test_linux_maps_analyzes_native_metadata_without_dumping(tmp_path, monkeypatch, synthetic_maps):
    monkeypatch.setattr(
        synthetic_maps, "vma_dump", lambda *_: fail("Metadata analysis must not dump pages")
    )
    request = Request(tmp_path / "capture.raw", "linux", [], (), "plugins", {})
    files = []
    result = run_item(
        request,
        LINUX_MAPS,
        {"pid": [1], "address": ["0x1001"]},
        tmp_path,
        tmp_path,
        0,
        (0, 100, 4096),
        files,
    )
    assert result["status"] == "complete", result.get("error")
    assert result["row_count"] == 1
    assert not files
    with (tmp_path / result["file"]).open(newline="", encoding="utf-8") as stream:
        [row] = csv.DictReader(stream)
    assert (row["PID"], row["Start"], row["End"], row["File output"]) == (
        "1",
        "0x1000",
        "0x1010",
        "Disabled",
    )

    forbidden = run_item(
        request, LINUX_MAPS, {"dump": True}, tmp_path, tmp_path, 1, (0, 100, 4096), files
    )
    assert forbidden["status"] == "error"
    assert "Unsupported parameters: dump" in forbidden["error"]
    assert not files
    assert not (tmp_path / "result-0001.csv").exists()


@mark.parametrize(("address", "expected"), [("0x1010", b"B" * 16), ("0x1020", None)])
def test_linux_maps_extracts_only_the_region_containing_the_address(
    tmp_path, synthetic_maps, address, expected
):
    request = Request(tmp_path / "capture.raw", "linux", [], (), "extract", {})
    files = []
    result = run_item(
        request,
        LINUX_MAPS,
        {"pid": [1], "address": [address]},
        tmp_path,
        tmp_path,
        0,
        (0, 100, 4096),
        files,
    )
    payloads = [(tmp_path / entry["file"]).read_bytes() for entry in files]
    assert payloads == ([expected] if expected is not None else [])
    assert result["row_count"] == len(payloads)
    assert result["status"] == ("complete" if expected is not None else "empty"), result.get(
        "error"
    )


@mark.parametrize(
    ("family", "plugin", "parameters", "diagnostic"),
    [
        ("linux", PATH_EXTRACTION, {"find": "/tmp/*"}, "exact normalized path"),
        ("linux", PATH_EXTRACTION, {"find": "/tmp/../tmp/example.log"}, "exact normalized path"),
        ("linux", PATH_EXTRACTION, {"find": "/etc/shadow"}, "credential location"),
        (
            "linux",
            PATH_EXTRACTION,
            {"find": "/home/fixture/.ssh/id_ed25519"},
            "credential location",
        ),
        (
            "linux",
            PATH_EXTRACTION,
            {"find": "/tmp/test.log", "inode": 1024},
            "Unsupported parameters",
        ),
        (
            "linux",
            INODE_EXTRACTION,
            {"inode": 1024, "find": "/tmp/test.log"},
            "Unsupported parameters",
        ),
        (
            "windows",
            VIRTUAL_EXTRACTION,
            {"virtaddr": [1024], "physaddr": [2048]},
            "Unsupported parameters",
        ),
        ("windows", PHYSICAL_EXTRACTION, {"physaddr": [1024, 2048]}, "one positive physaddr"),
        (
            "windows",
            PHYSICAL_EXTRACTION,
            {"physaddr": [1024], "filter": ".*"},
            "Unsupported parameters",
        ),
    ],
)
def test_extraction_rejects_broad_or_ambiguous_selectors_before_reading_capture(
    tmp_path, family, plugin, parameters, diagnostic
):
    capture = tmp_path / "capture.raw"
    request = Request(capture, family, [(plugin, parameters)], (), "extract", {})
    files = []
    result = run_item(request, plugin, parameters, tmp_path, tmp_path, 0, (0, 100, 1024), files)
    assert result["status"] == "error"
    assert diagnostic in result["error"]
    assert files == []
    assert not list(tmp_path.iterdir())


def test_unclosed_native_file_handle_cannot_publish_partial_output(tmp_path):
    import gc

    from kogarasu_volweb_worker.__main__ import extraction_handler

    files = []
    handler = extraction_handler(tmp_path, VIRTUAL_EXTRACTION, files, 32, 0)
    interrupted = handler("unreadable.bin")
    interrupted.write(b"only the first page")
    del interrupted
    gc.collect()
    assert files == []
    assert not list(tmp_path.iterdir())
