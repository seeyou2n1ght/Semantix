"""Convert recall results without creating an Arrow scalar per vector element."""

import pyarrow as pa


def recall_rows(table: pa.Table, *, vector_views: bool = False) -> list[dict]:
    """Keep dense float32 vectors as read-only views for ranking, or lists for export."""
    if "vector" not in table.column_names:
        return table.to_pylist()
    vectors = table.column("vector")
    if not (pa.types.is_fixed_size_list(vectors.type)
            and pa.types.is_float32(vectors.type.value_type)):
        return table.to_pylist()

    converted = []
    width = vectors.type.list_size
    for chunk in vectors.chunks:
        # Null lists/elements retain Arrow's None semantics through its normal
        # conversion. Dense production vectors take the bulk NumPy path.
        values = chunk.values.slice(chunk.offset * width, len(chunk) * width)
        if chunk.null_count or values.null_count:
            converted.extend(chunk.to_pylist())
        else:
            matrix = values.to_numpy().reshape(len(chunk), width)
            converted.extend(matrix if vector_views else matrix.tolist())
    rows = table.drop(["vector"]).to_pylist()
    for row, vector in zip(rows, converted):
        row["vector"] = vector
    return rows
