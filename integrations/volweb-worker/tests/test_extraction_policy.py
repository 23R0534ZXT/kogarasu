from kogarasu_volweb_worker.__main__ import Request, run_item
from kogarasu_volweb_worker.catalog import PREFIX, catalog
from pytest import mark

PATH_EXTRACTION = PREFIX + "linux.pagecache.InodePagesByPath"
PHYSICAL_EXTRACTION = PREFIX + "windows.dumpfiles.DumpFilesPhysical"
VIRTUAL_EXTRACTION = PREFIX + "windows.dumpfiles.DumpFiles"
INODE_EXTRACTION = PREFIX + "linux.pagecache.InodePages"
RECOVER_FILESYSTEM = PREFIX + "linux.pagecache.RecoverFs"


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
