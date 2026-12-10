"""SQL projection for building an original-column map from primitive Arrow columns."""


def compact_fields(indices, columns):
    """Keep the original field positions, explicit empty strings and source order."""
    entries = ",".join(
        f"struct_pack(key := {index}, value := {column})"
        for index, column in zip(indices, columns, strict=True)
    )
    return f"map_from_entries(list_filter([{entries}], item -> item.value IS NOT NULL))"


def native_dense_projection(source, clock, indices):
    """Transfer the original strings once and construct the map on its final writer.

    An Arrow map crossing the two DuckDB connections is validated, copied and
    rebuilt on both sides. Primitive strings can pass through that boundary
    directly. The clock still runs on the original analysis with its own view.
    """
    columns = [source.column(i) for i in range(len(indices))]
    query = f"SELECT __row_id,{clock} AS clock,{','.join(columns)} FROM events"
    return query, ("clock", compact_fields(indices, columns))
