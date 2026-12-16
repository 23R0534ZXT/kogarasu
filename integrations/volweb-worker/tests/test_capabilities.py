import csv
import struct
from types import SimpleNamespace

import pytest
from kogarasu_volweb_worker.__main__ import Request, run_item
from kogarasu_volweb_worker.catalog import PREFIX

CAPABILITIES = PREFIX + "linux.capabilities.Capabilities"


@pytest.mark.parametrize("layout", ["cap", "val", "unknown"])
def test_linux_capabilities_decodes_legacy_and_current_isf_layouts(tmp_path, monkeypatch, layout):
    from volatility3.framework import automagic, exceptions, objects, plugins
    from volatility3.framework.layers.physical import BufferDataLayer
    from volatility3.framework.symbols import native
    from volatility3.framework.symbols.linux.extensions import kernel_cap_t
    from volatility3.plugins.linux.capabilities import Capabilities
    from volatility3.plugins.linux.pslist import PsList

    tasks = []
    monkeypatch.setattr(Capabilities, "unsatisfied", lambda *_: {})
    monkeypatch.setattr(automagic, "available", lambda _: [])
    monkeypatch.setattr(
        PsList,
        "list_tasks",
        lambda *_args, filter_func: (task for task in tasks if not filter_func(task)),
    )

    def construct(context, _automagics, plugin, _config_path, _progress, handler):
        memory = struct.pack("<5Q", 0, (1 << 41) - 1, (1 << 34) | 1, 1 << 13, 1)
        context.layers.add_layer(
            BufferDataLayer(context, "fixture", "cap_buffer", memory + b"init\0" + bytes(32))
        )
        context.symbol_space.append(native.x64NativeTable)
        context.config["plugins.Capabilities.kernel"] = context.module(
            "native", "cap_buffer", 0
        ).name

        array = objects.templates.ObjectTemplate(
            objects.Array,
            "native!array",
            count=2,
            subtype=native.x64NativeTable.get_type("unsigned int"),
        )
        val = native.x64NativeTable.get_type("unsigned long long")
        members = {"cap": (0, array)} if layout == "cap" else {layout: (0, val)}
        template = objects.templates.ObjectTemplate(
            kernel_cap_t, "native!kernel_cap_t", size=8, members=members
        )
        caps = [context.object(template, "cap_buffer", offset=8 * index) for index in range(5)]
        name = objects.templates.ObjectTemplate(
            objects.Array, "native!array", count=5, subtype=native.x64NativeTable.get_type("char")
        )
        tasks.append(
            SimpleNamespace(
                comm=context.object(name, "cap_buffer", offset=40),
                pid=1,
                tgid=1,
                get_parent_pid=lambda: 0,
                cred=SimpleNamespace(euid=0),
                real_cred=SimpleNamespace(
                    cap_inheritable=caps[0],
                    cap_permitted=caps[1],
                    cap_effective=caps[2],
                    cap_bset=caps[3],
                    cap_ambient=caps[4],
                    has_member=lambda member: member == "cap_ambient" and layout == "val",
                ),
            )
        )
        constructed = plugin(context, "plugins.Capabilities")
        constructed.set_open_method(handler)
        return constructed

    monkeypatch.setattr(plugins, "construct_plugin", construct)
    request = Request(tmp_path / "capture.raw", "linux", [], (), "plugins", {})
    results = run_item(
        request, CAPABILITIES, {"pids": [1]}, tmp_path, tmp_path, 0, (0, 10, 4096), []
    )

    if layout == "unknown":
        assert results["status"] == "error"
        assert "Unsupported kernel capabilities implementation" in results["error"]
        return

    assert results["status"] == "complete", results.get("error")
    with (tmp_path / results["file"]).open(newline="", encoding="utf-8") as stream:
        [row] = csv.DictReader(stream)
    assert row["Name"] == "init"
    assert row["Pid"] == "1"
    assert row["cap_inheritable"] == ""
    assert row["cap_permitted"] == "all"
    assert row["cap_effective"] == "chown, syslog"
    assert row["cap_bounding"] == "net_raw"
    assert row["cap_ambient"] == ("chown" if layout == "val" else "")

    if layout == "cap":
        # The independent pinned native decoder still rejects the old typedef.
        with pytest.raises(exceptions.VolatilityException, match="Unsupported kernel capabilities"):
            Capabilities._decode_cap(tasks[0].real_cred.cap_effective)
