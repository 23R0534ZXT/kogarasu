"""Scratch analyses for result sets with citations back to the original evidence."""

import csv
import json
import sqlite3
from contextlib import closing

from fireblade.core.case_package import check_cancelled
from fireblade.core.engine import Case


def write_grid(library, folder, columns, records):
    """Import a bounded stream of rows and keep citations out of the grid schema."""
    source = folder / "overview.csv"
    with (
        source.open("w", encoding="utf-8", newline="") as stream,
        closing(sqlite3.connect(folder / "citations.db")) as citations,
    ):
        writer = csv.writer(stream)
        writer.writerow(columns)
        citations.execute("CREATE TABLE citations (id INTEGER PRIMARY KEY, target TEXT NOT NULL)")
        batch = []
        for ordinal, (values, target) in enumerate(records, 1):
            writer.writerow(values)
            batch.append((ordinal, json.dumps(target)))
            if len(batch) == 512:
                check_cancelled()
                citations.executemany("INSERT INTO citations VALUES (?, ?)", batch)
                batch.clear()
        if batch:
            citations.executemany("INSERT INTO citations VALUES (?, ?)", batch)
        citations.commit()
    with closing(Case(folder / "overview.duckdb", settings=library._settings())) as grid:
        grid.import_csv(source, delimiter=",")
    return folder / "overview.duckdb"


def citation(folder, row):
    with closing(sqlite3.connect(folder / "citations.db")) as database:
        found = database.execute("SELECT target FROM citations WHERE id = ?", (row,)).fetchone()
        return json.loads(found[0]) if found else None
