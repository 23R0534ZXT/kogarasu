"""Explicit opt-in for the standalone, air-gapped Host deployment."""

import os


def enabled() -> bool:
    return os.environ.get("FIREBLADE_OFFLINE", "").strip().lower() in {"1", "true", "yes", "on"}
