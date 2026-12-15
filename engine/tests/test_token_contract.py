"""Token contract tests: technical symbols, single ASCII tokens, and Vault IDF stats."""
import os
import sys
from unittest.mock import MagicMock

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.index_service import IndexService
from services.lexical import (
    query_terms,
    matching_terms,
    tokenize_for_fts,
    lexical_idf_coverage,
)
from storage.lancedb_storage import LanceDBStorage


def test_technical_symbol_tokens_roundtrip_without_single_c_collision(tmp_path):
    storage = LanceDBStorage(str(tmp_path / "tok"))
    emb = MagicMock()
    emb.encode.side_effect = lambda chunks: [[0.5] * storage.dim for _ in chunks]
    idx = IndexService(storage, emb)
    idx.upsert_documents([
        {"vault_id": "v", "path": "cpp.md", "text": "C++ smart pointers and RAII"},
        {"vault_id": "v", "path": "csharp.md", "text": "C# async await Task"},
        {"vault_id": "v", "path": "plain_c.md", "text": "C struct alignment and offsetof"},
    ])
    storage.rebuild_fts_index()

    cpp_tokens = tokenize_for_fts("C++ smart pointers")
    assert "tokcpp" in cpp_tokens
    assert matching_terms(cpp_tokens, ["c"], include_single_ascii=True) == []
    assert matching_terms(cpp_tokens, ["tokcpp"], include_single_ascii=True) == ["tokcpp"]

    plain_c_tokens = tokenize_for_fts("C struct alignment")
    assert matching_terms(plain_c_tokens, ["c"], include_single_ascii=True) == ["c"]
    assert lexical_idf_coverage(plain_c_tokens, query_terms("C struct")) > 0.8
    storage.close()


def test_alphanumeric_identities_preserved_in_vault_idf(tmp_path):
    storage = LanceDBStorage(str(tmp_path / "alpha"))
    emb = MagicMock()
    emb.encode.side_effect = lambda chunks: [[0.2] * storage.dim for _ in chunks]
    idx = IndexService(storage, emb)
    idx.upsert_documents([
        {"vault_id": "v", "path": "a.md", "text": "GPT4o Python3 Go Next.js"},
        {"vault_id": "v", "path": "b.md", "text": "Python3 backend architecture"},
    ])
    stats = idx.compute_vault_lexical_stats("v")
    assert stats["total_docs"] == 2
    idf = storage.get_vault_idf("v")
    assert "gpt4o" in idf
    assert "python3" in idf
    assert "toknextjs" in idf
    assert idf["gpt4o"] > idf["python3"]
    storage.close()
