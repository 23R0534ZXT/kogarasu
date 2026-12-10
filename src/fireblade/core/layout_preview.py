"""A bounded sample read from the exact records written to the staged global grid."""

import duckdb

from fireblade.core.sparse_union import FIELD_COLUMN, PREFIX


def enable_preview(collection, case, mode, headers, total_rows, *, compact=False):
    publish = getattr(collection, "on_layout_preview", None)
    if mode != "combined" or publish is None or total_rows <= 0:
        return
    needed = min(20, total_rows)
    copied = 0

    def after_write(count):
        nonlocal copied
        copied += count
        if copied < needed:
            return
        case._layout_preview = None
        names = headers[:12]
        fields = []
        for i in range(len(names)):
            column = (
                f'map_extract_value("{FIELD_COLUMN}", {i})' if compact and i >= PREFIX else f"c{i}"
            )
            if compact and i >= PREFIX and getattr(case, "_columnar_fields", None):
                from fireblade.core.columnar_union import projected_column

                column = projected_column(case._columnar_fields, i, staged=True)
            fields.append(
                f"CASE WHEN length({column}) > 512 THEN left({column}, 511) || '…' ELSE {column} END"
            )
        try:
            page = case.db.execute(
                f"SELECT __row_id,{','.join(fields)} FROM events "
                f"WHERE __row_id BETWEEN 1 AND {needed} ORDER BY __row_id"
            ).fetchall()
        except duckdb.Error:
            return
        if [r[0] for r in page] != list(range(1, needed + 1)):
            return
        publish(
            dict(
                label="Combined grid",
                columns=[name if len(name) <= 256 else name[:255] + "…" for name in names],
                rows=[r[1:] for r in page],
                total_columns=len(headers),
                total_rows=total_rows,
            )
        )

    case._layout_preview = after_write


def rows_written(case, count):
    callback = getattr(case, "_layout_preview", None)
    if callback:
        callback(count)


def discard_preview(collection, mode):
    publish = getattr(collection, "on_layout_preview", None)
    if mode == "combined" and publish is not None:
        publish(None)
