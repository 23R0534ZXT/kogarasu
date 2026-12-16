"""Render events for a single native Volatility Timeliner instance."""

import logging

from volatility3.framework import renderers
from volatility3.plugins.timeliner import TimeLinerType

logger = logging.getLogger(__name__)
DATE_COLUMNS = (
    TimeLinerType.CREATED,
    TimeLinerType.MODIFIED,
    TimeLinerType.ACCESSED,
    TimeLinerType.CHANGED,
)


def timeline_rows(timeliner, sources):
    events = {}
    for index, source in enumerate(sources):
        plugin = type(source).__name__
        timeliner._progress_callback(index * 100 // len(sources), f"Running plugin {plugin}...")
        source_events = {}
        try:
            for description, kind, timestamp in source.generate_timeline():
                source_events.setdefault(description, {})[kind] = timestamp
        except TimeoutError:
            raise
        except Exception as error:
            logger.info("Timeline source %s failed: %s", plugin, error)
            continue
        for description, dates in source_events.items():
            events.setdefault((plugin, description), {}).update(dates)

    absent = renderers.NotApplicableValue()
    rows = (
        (0, (plugin, description, *(dates.get(kind, absent) for kind in DATE_COLUMNS)))
        for (plugin, description), dates in events.items()
    )
    yield from sorted(rows, key=timeliner._sort_function)
