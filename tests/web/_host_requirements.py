"""Capability prerequisites for scenarios using Host's secure Linux-container store."""

import os

import pytest

requires_posix_host_store = pytest.mark.skipif(
    not all(hasattr(os, name) for name in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK"))
    or not {os.open, os.mkdir, os.rename, os.unlink}.issubset(getattr(os, "supports_dir_fd", ())),
    reason="Host memory/recovery store needs POSIX no-follow directory handles and dir_fd",
)
