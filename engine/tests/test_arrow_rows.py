"""Arrow recall conversion must preserve the existing Python row payload."""
import pyarrow as pa
import pytest

from storage.arrow_rows import recall_rows


@pytest.mark.parametrize("vector_type", [
    pa.list_(pa.float32(), 3), pa.list_(pa.float64(), 3),
    pa.list_(pa.float32()), pa.float32(),
])
def test_conversion_matches_arrow_for_current_and_legacy_vectors(vector_type):
    vectors = ([1., 2., 3.], None, [4., None, 6.], [7., 8., 9.])
    if pa.types.is_floating(vector_type):
        vectors = [1., None, 3., 4.]
    table = pa.table({
        "path": ['a', 'b', 'c', 'd'],
        "vector": pa.array(vectors, type=vector_type),
        "tags": [['x'], None, [], ['y', 'z']],
        "_distance": [0.1, None, 0.3, 0.4],
        "_score": [1., 2., 3., 4.],
        "metadata": [{'a': 1}, None, {'a': 3}, {'a': 4}],
    })
    for result in [table, table.slice(1, 2), table.slice(0, 0),
                   pa.concat_tables([table.slice(0, 1), table.slice(1, 3)])]:
        assert recall_rows(result) == result.to_pylist()


def test_dense_sliced_multichunk_vectors_match_arrow():
    vectors = pa.array([[float(i), float(i + 1)] for i in range(8)],
                       type=pa.list_(pa.float32(), 2))
    chunks = pa.chunked_array([vectors.slice(2, 2), vectors.slice(6, 2)])
    table = pa.table({'vector': chunks, 'path': ['a', 'b', 'c', 'd']})
    assert recall_rows(table) == table.to_pylist()
    assert recall_rows(table.slice(1, 2)) == table.slice(1, 2).to_pylist()
    rows = recall_rows(table.slice(1, 2), vector_views=True)
    assert [r['vector'].tolist() for r in rows] == [[3., 4.], [6., 7.]]
    assert all(not r['vector'].flags.writeable for r in rows)
    assert recall_rows(table.slice(0, 0), vector_views=True) == []


def test_no_vector_and_empty_schema_preserve_payload():
    for table in [pa.table({'path': ['a', None]}), pa.table({}),
                  pa.table({'vector': pa.array([], type=pa.list_(pa.float32(), 2))})]:
        assert recall_rows(table) == table.to_pylist()


def test_conversion_errors_propagate():
    class BrokenTable:
        column_names = []

        def to_pylist(self):
            raise RuntimeError('controlled conversion failure')

    with pytest.raises(RuntimeError, match='controlled conversion failure'):
        recall_rows(BrokenTable())
