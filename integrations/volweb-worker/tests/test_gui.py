import pytest
from kogarasu_volweb_worker.catalog import runtime_registry
from kogarasu_volweb_worker.gui import GUI_PLUGINS, gui_pool_offsets


@pytest.mark.parametrize("plugin", sorted(GUI_PLUGINS))
def test_gui_scan_keeps_the_addresses_usable_in_the_session_layer(plugin, monkeypatch):
    runtime_registry()
    from volatility3.plugins.windows.poolscanner import PoolConstraint, PoolScanner

    virtual_address = 0xFFFF900000004120
    physical_address = 0x1234120

    def scan(_context, _kernel, _table, _constraints, scan_layer_name=None):
        return [physical_address if scan_layer_name == "physical" else virtual_address]

    monkeypatch.setattr(PoolScanner, "generate_pool_scan_extended", staticmethod(scan))
    window = PoolConstraint(b"Wind", "gui!tagWINDOWSTATION")
    file = PoolConstraint(b"File", "nt!_FILE_OBJECT")

    with gui_pool_offsets(plugin):
        assert PoolScanner.generate_pool_scan_extended(
            None, "kernel", "gui", [window], scan_layer_name="physical"
        ) == [virtual_address]
        assert PoolScanner.generate_pool_scan_extended(
            None, "kernel", "nt", [file], scan_layer_name="physical"
        ) == [physical_address]

    assert PoolScanner.generate_pool_scan_extended(
        None, "kernel", "gui", [window], scan_layer_name="physical"
    ) == [physical_address]
