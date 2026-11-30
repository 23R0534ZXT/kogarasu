"""A complete hierarchy indexed on disk with a bounded visible window.

Integer subtree spans give every group and leaf an absolute position. This
avoids sorting a variable-width path array for every source record, which can
exhaust a small DuckDB budget even when ordinary external sorts spill to disk.
"""

import json
import uuid
from dataclasses import replace

import duckdb

from fireblade.core.summaries import group_expression, group_sort_terms, summary_expressions


def build_outline(case, view, progress=lambda _: None):
    key = (replace(view, expand_all=False).to_json(), case._bookmark_revision)
    if case._outline_key == key:
        return
    prefix = "__outline_" + uuid.uuid4().hex
    owned = []
    stage = "initialisation"
    groupcols = [group_expression(case, view, c) for c in view.groups]
    if not groupcols:
        raise ValueError("Choisissez au moins une colonne de regroupement")
    summaries = summary_expressions(case, view)
    where, args = case.where(view)
    count = len(groupcols)
    footer_count = 0 if view.group_footer_mode == "hidden" else 1
    preserve = case.db.execute("SELECT current_setting('preserve_insertion_order')").fetchone()[0]

    def create(suffix, query, parameters=()):
        name = prefix + suffix
        owned.append(name)
        case.check_cancelled()
        case.db.execute(f'CREATE TEMP TABLE "{name}" AS ' + query, parameters)
        return name

    def equal(left, right, depth):
        return " AND ".join(f"{left}.g{i} IS NOT DISTINCT FROM {right}.g{i}" for i in range(depth))

    try:
        with case.serial_query_threads():
            # All ordering is explicit in ranks/positions; preserving physical
            # insertion order here only retains unnecessary operator buffers.
            case.db.execute("SET preserve_insertion_order=false")
            for depth in range(1, count + 1):
                stage = f"agrégation du niveau {depth}/{count}"
                progress("Index du dépliage · " + stage + "…")
                fields = ", ".join(f"{col} AS g{i}" for i, col in enumerate(groupcols[:depth]))
                aggregates = "".join(f", {expr} AS s{i}" for i, expr in enumerate(summaries))
                query = (
                    f"SELECT {fields}, count(*) AS n{aggregates} FROM events{where} GROUP BY "
                    + ", ".join(groupcols[:depth])
                )
                parts = []
                for kind, summary, descending in group_sort_terms(view, view.groups[depth - 1]):
                    primary = (
                        "n"
                        if kind == "count"
                        else f"g{depth - 1}"
                        if kind == "value"
                        else f"s{summary}"
                    )
                    parts.append(primary + (" DESC" if descending else " ASC") + " NULLS LAST")
                order = ", ".join(parts + [f"g{depth - 1} ASC NULLS LAST"])
                partition = (
                    "PARTITION BY " + ",".join(f"g{i}" for i in range(depth - 1)) + " "
                    if depth > 1
                    else ""
                )
                create(
                    f"_rank{depth}",
                    f"SELECT *,row_number() OVER ({partition}ORDER BY {order}) AS rank FROM ({query}) grouped",
                    args,
                )
            # A group's span is its own header plus every child subtree. The
            # deepest groups contain source rows directly, so span = n + 1.
            for depth in range(count, 0, -1):
                stage = f"étendue du niveau {depth}/{count}"
                if depth == count:
                    create(
                        f"_span{depth}",
                        f'SELECT *,cast(n+1+{footer_count} AS BIGINT) AS span FROM "{prefix}_rank{depth}"',
                    )
                else:
                    parent_fields = ",".join(f"g{i}" for i in range(depth))
                    children = f'SELECT {parent_fields},sum(span) AS span FROM "{prefix}_span{depth + 1}" GROUP BY {parent_fields}'
                    create(
                        f"_span{depth}",
                        f'SELECT g.*,cast(coalesce(c.span,0)+1+{footer_count} AS BIGINT) AS span FROM "{prefix}_rank{depth}" g LEFT JOIN ({children}) c ON '
                        + equal("g", "c", depth),
                    )
            # Prefix sums operate on group tables, not on a variable-width key
            # duplicated for millions of leaves.
            for depth in range(1, count + 1):
                stage = f"position du niveau {depth}/{count}"
                partition = (
                    "PARTITION BY " + ",".join(f"g.g{i}" for i in range(depth - 1)) + " "
                    if depth > 1
                    else ""
                )
                previous = f"coalesce(sum(g.span) OVER ({partition}ORDER BY g.rank ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING),0)"
                base = "0" if depth == 1 else "p.start"
                join = (
                    ""
                    if depth == 1
                    else f' JOIN "{prefix}_pos{depth - 1}" p ON ' + equal("g", "p", depth - 1)
                )
                create(
                    f"_pos{depth}",
                    f'SELECT g.*,{base} AS parent,cast({base}+1+{previous} AS BIGINT) AS start FROM "{prefix}_span{depth}" g'
                    + join,
                )
            stage = "position des enregistrements"
            progress("Index du dépliage · " + stage + "…")
            join = " AND ".join(
                f"p.g{i} IS NOT DISTINCT FROM {col}" for i, col in enumerate(groupcols)
            )
            leaves = f'SELECT cast(p.start+row_number() OVER (PARTITION BY p.start{case.order(view)}) AS BIGINT) AS position,p.start AS parent,__row_id AS row_id FROM events JOIN "{prefix}_pos{count}" p ON {join}{where}'
            create("_leaves", leaves, args)
            unions = []
            for depth in range(1, count + 1):
                path = ",".join(f"g{i}" for i in range(depth))
                sums = "".join(f",s{i}" for i in range(len(summaries)))
                unions.append(
                    f'SELECT start AS position,{depth} AS depth,NULL::BIGINT AS row_id,to_json([{path}]) AS path,n,span,parent{sums} FROM "{prefix}_pos{depth}"'
                )
                if footer_count:
                    owner = "parent" if view.group_footer_mode == "always" else "start"
                    unions.append(
                        f'SELECT start+span-1 AS position,{-depth} AS depth,NULL::BIGINT AS row_id,to_json([{path}]) AS path,n,span,{owner} AS parent{sums} FROM "{prefix}_pos{depth}"'
                    )
            sums = ",NULL" * len(summaries)
            unions.append(
                f'SELECT position,0 AS depth,row_id,NULL AS path,NULL AS n,NULL::BIGINT AS span,parent{sums} FROM "{prefix}_leaves"'
            )
            stage = "assemblage de l’index"
            name = create("_ready", " UNION ALL ".join(unions))
            case.check_cancelled()
            case.db.execute("BEGIN")
            try:
                case.db.execute('DROP TABLE IF EXISTS "__fireblade_outline"')
                case.db.execute(f'ALTER TABLE "{name}" RENAME TO "__fireblade_outline"')
                with case.finalizing_transaction():
                    case.check_cancelled()
                    case.db.execute("COMMIT")
            except BaseException:
                with case.finalizing_transaction():
                    case.db.execute("ROLLBACK")
                raise
            case._outline_key = key
            case._visible_outline_key = None
    except Exception as exc:
        from fireblade.core.errors import OperationCancelled

        if isinstance(exc, (OperationCancelled, duckdb.InterruptException)):
            raise
        raise RuntimeError(f"Index du dépliage ({stage}) : {exc}") from exc
    finally:
        with case.finalizing_transaction():
            for name in reversed(owned):
                case.db.execute(f'DROP TABLE IF EXISTS "{name}"')
            case.db.execute("SET preserve_insertion_order=" + ("true" if preserve else "false"))


def outline_page(case, view, offset=0, limit=None, progress=lambda _: None):
    case.validate_view(view)
    limit = max(1, min(limit or case.settings.page_size, case.settings.page_size))
    offset = max(0, offset)
    with case.operation():
        build_outline(case, view, progress)
        sums = "".join(f",s{i}" for i in range(len(view.summaries)))
        index = case.db.execute(
            f'SELECT depth,path,n{sums},row_id FROM "__fireblade_outline" WHERE position>? AND position<=? ORDER BY position',
            [offset, offset + limit],
        ).fetchall()
        return _decode_page(case, index)


def _decode_page(case, index):
    ids = [row[-1] for row in index if row[0] == 0]
    # Fetch only the selected IDs. A wide LEFT JOIN can otherwise build a
    # hash table of evidence payloads before the page limit is applied.
    values = case.rows_by_ids(ids)
    result = []
    for row in index:
        group = bool(row[0])
        path = tuple(json.loads(row[1])) if group else ()
        cells = (path[-1], row[2], *row[3:-1]) if group else values[row[-1]]
        record = dict(group=group, path=path, values=cells)
        if row[0] < 0:
            record["footer"] = True
        result.append(record)
    return result


def partial_outline_page(case, view, offset, limit, expanded, branches):
    """Page mixed expanded/collapsed branches using the existing on-disk positions."""
    with case.operation():
        build_outline(case, view)
        paths = frozenset(map(tuple, branches))
        if not expanded:
            # A previously opened descendant is dormant while any ancestor is closed.
            paths = {p for p in paths if all(p[:n] in paths for n in range(1, len(p)))}
        # Serialize group values with the same DuckDB function used to build the index.
        chosen = "depth>0 AND path IN (SELECT to_json(unnest(?::VARCHAR[][])))"
        sums = "".join(f",s{i}" for i in range(len(view.summaries)))
        columns = f"depth,path,n{sums},row_id"
        if expanded:
            # A whole collapsed subtree occupies a single physical interval. Skip it
            # before reading the page, even when millions of other leaves stay open.
            maximum = case.db.execute("SELECT count(*) FROM __fireblade_outline").fetchone()[0]
            closed = case.db.execute(
                f"SELECT position,span FROM __fireblade_outline WHERE {chosen} ORDER BY position",
                [list(paths)],
            ).fetchall()
            first = 1
            ranges = []
            for start, span in closed:
                if start < first:
                    continue  # already hidden by an ancestor
                ranges.append((first, start))
                first = start + span - int(view.group_footer_mode == "always")
            ranges.append((first, maximum))
            total = sum(last - first + 1 for first, last in ranges)
            offset = min(offset, max(0, (total - 1) // limit * limit))
            skip = offset
            index = []
            for first, last in ranges:
                length = last - first + 1
                if skip >= length:
                    skip -= length
                    continue
                first += skip
                skip = 0
                last = min(last, first + limit - len(index) - 1)
                index.extend(
                    case.db.execute(
                        f"SELECT {columns} FROM __fireblade_outline WHERE position BETWEEN ? AND ? "
                        "ORDER BY position",
                        [first, last],
                    ).fetchall()
                )
                if len(index) == limit:
                    break
        else:
            # Root rows belong to parent zero. A header's absolute position is the
            # parent of its direct children, including evidence rows at the last level.
            key = frozenset(paths)
            if case._visible_outline_key != key:
                case.db.execute(
                    "CREATE OR REPLACE TEMP TABLE __fireblade_visible_outline AS "
                    "SELECT position,row_number() OVER (ORDER BY position) AS visible "
                    "FROM __fireblade_outline WHERE parent=0 OR parent IN "
                    f"(SELECT position FROM __fireblade_outline WHERE {chosen})",
                    [list(paths)],
                )
                case._visible_outline_key = key
            total = case.db.execute("SELECT count(*) FROM __fireblade_visible_outline").fetchone()[
                0
            ]
            offset = min(offset, max(0, (total - 1) // limit * limit))
            index = case.db.execute(
                f"SELECT {columns} FROM __fireblade_visible_outline v "
                "JOIN __fireblade_outline USING (position) WHERE v.visible>? AND v.visible<=? "
                "ORDER BY v.visible",
                [offset, offset + limit],
            ).fetchall()
        return _decode_page(case, index), total, offset
