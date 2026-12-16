"""Preserve virtual pool offsets for Windows desktop and window enumeration."""

from contextlib import contextmanager
from unittest.mock import patch

GUI_PLUGINS = {
    "volatility3.plugins.windows.deskscan.DeskScan",
    "volatility3.plugins.windows.desktops.Desktops",
    "volatility3.plugins.windows.windows.Windows",
    "volatility3.plugins.windows.windowstations.WindowStations",
}


@contextmanager
def gui_pool_offsets(plugin_id):
    if plugin_id not in GUI_PLUGINS:
        yield
        return

    from volatility3.plugins.windows.poolscanner import PoolScanner

    generate = PoolScanner.generate_pool_scan_extended

    def scan(
        context, kernel_module_name, object_symbol_table_name, constraints, scan_layer_name=None
    ):
        # The fork forces a physical scan for Wind and Desk. Their offsets
        # are then used as virtual addresses in the discovered session layer.
        # Let the original scanner select its normal Windows scan layer.
        if constraints and all(item.tag in {b"Wind", b"Desk"} for item in constraints):
            scan_layer_name = None
        return generate(
            context,
            kernel_module_name,
            object_symbol_table_name,
            constraints,
            scan_layer_name=scan_layer_name,
        )

    with patch.object(PoolScanner, "generate_pool_scan_extended", staticmethod(scan)):
        yield
