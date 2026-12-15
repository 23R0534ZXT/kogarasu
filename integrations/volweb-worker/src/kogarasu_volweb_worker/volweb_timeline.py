# SPDX-License-Identifier: GPL-3.0-only
"""VolWeb's timeline graph grouping for chronologically ordered event rows.

Adapted from the VolWeb contributors' build_timeline, v3.16.0,
83cc22cc6952d0f9972d650f22836b3a0371fdfc, backend/volatility_engine/utils.py:151–170.
Modified for Kogarasu on 2026-12-15.
"""

from collections.abc import Iterable, Iterator


def build_timeline(data: Iterable[dict[str, str]]) -> Iterator[tuple[str, int]]:
    """Group adjacent records by creation timestamp without altering the input rows."""
    saved_date = ""
    nb_event = 0
    for plugin in data:
        actual_date = plugin["Created Date"]
        if not actual_date:
            continue
        if actual_date != saved_date:
            if nb_event:
                yield saved_date, nb_event
            saved_date = actual_date
            nb_event = 1
        else:
            nb_event += 1
    if nb_event:
        yield saved_date, nb_event
