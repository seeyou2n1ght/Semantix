"""Bounded, private snapshot diagnostic: first recall window 80 versus 120.

Run with engine's uv environment. Output contains counts/times/comparisons only;
all note contents, paths, query vectors and raw candidates stay in memory.
"""
import argparse
from collections import defaultdict
import json
import os
from pathlib import Path
import random
import shutil
import sys
import tempfile
from time import perf_counter
from types import SimpleNamespace

from radar_latency import query_set

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'engine'))


def run(args, db):
    os.environ.update(SEMANTIX_DB_PATH=str(db), HF_HUB_OFFLINE='1',
                      TRANSFORMERS_OFFLINE='1', SEMANTIX_TESTING='1',
                      SEMANTIX_LOG_LEVEL='ERROR')
    from config import ranking_config
    from services.embedding_service import embedding_service
    from services.lexical import query_terms
    from services.retrieval_service import RetrievalService
    from storage.arrow_rows import recall_rows
    from storage.lancedb_storage import LanceDBStorage

    storage = LanceDBStorage(str(db))
    service = RetrievalService(storage)
    vault, queries, dataset = query_set(SimpleNamespace(storage=storage), True)
    embedding_service._load_model()
    if not embedding_service.is_ready or embedding_service.active_device != 'cuda':
        raise RuntimeError('Diagnostic requires the cached CUDA embedding model')
    vectors = []
    for context, _, _ in queries:
        title = context['title'].strip()
        if title.lower().endswith('.md'):
            title = title[:-3]
        vectors.append(embedding_service.encode_query(f'[{title}]\n{context["text"]}'))

    records = []
    comparisons = []
    for q, ((context, excludes, _), vector) in enumerate(zip(queries, vectors)):
        escaped = storage._escape_sql_string
        base = f"vault_id = '{escaped(vault)}'"
        if excludes:
            base += ' AND path NOT IN (' + ', '.join(f"'{escaped(p)}'" for p in excludes) + ')'
        fts = ' '.join(query_terms(context['text'], set()))
        for repetition in range(args.rounds + 1):
            windows = [80, 120]
            random.Random(1202 + q * 17 + repetition).shuffle(windows)
            results = {}
            for window in windows:
                channels = {}
                for channel in ['vector', 'fts']:
                    seen = set()
                    calls = []

                    def fetch(scoped_filter, limit):
                        actual_limit = window if not calls else limit
                        started = perf_counter()
                        builder = (storage.table.search(vector).metric('cosine') if channel == 'vector'
                                   else storage.table.search(fts, query_type='fts'))
                        rows = recall_rows(builder.limit(actual_limit).where(scoped_filter).to_arrow())
                        elapsed = (perf_counter() - started) * 1000
                        paths = {r['path'] for r in rows}
                        calls.append(dict(ms=elapsed, rows=len(rows), unique=len(paths),
                                          added=len(paths - seen), limit=actual_limit))
                        seen.update(paths)
                        return rows

                    collected = []
                    for _ in range(ranking_config.RECALL_MAX_ROUNDS):
                        scoped = base
                        if seen:
                            scoped += ' AND path NOT IN (' + ', '.join(
                                f"'{escaped(p)}'" for p in sorted(seen)) + ')'
                        batch = fetch(scoped, ranking_config.RECALL_OVERFETCH_LIMIT)
                        collected.extend(batch)
                        # Exhaustion is relative to the actual first-window size.
                        if (len(seen) >= ranking_config.RECALL_CANDIDATE_LIMIT
                                or len(batch) < calls[-1]['limit']):
                            break
                    channels[channel] = service._apply_doc_diversity_guard(
                        collected, target_limit=ranking_config.RECALL_CANDIDATE_LIMIT)
                    if repetition:
                        records.append(dict(q=q, repetition=repetition, window=window,
                                            channel=channel, calls=calls))
                candidates = service._fuse_and_aggregate(
                    channels['vector'], channels['fts'], query_vector=vector)
                results[window] = (channels, candidates)
            left, right = results[80], results[120]
            def keys(rows):
                return [(r['path'], r.get('chunk_index', 0)) for r in rows]
            lc = {c.path: c for c in left[1]}
            rc = {c.path: c for c in right[1]}
            shared = lc.keys() & rc.keys()
            comparison = dict(q=q, repetition=repetition,
                channel_order_equal={ch: keys(left[0][ch]) == keys(right[0][ch]) for ch in left[0]},
                channel_pool_equal={ch: set(keys(left[0][ch])) == set(keys(right[0][ch])) for ch in left[0]},
                document_order_equal=list(lc) == list(rc), document_pool_equal=lc.keys() == rc.keys(),
                documents_80=len(lc), documents_120=len(rc), shared=len(shared),
                changed_passage=sum((lc[p].matched_chunk_index, lc[p].source_text) !=
                                    (rc[p].matched_chunk_index, rc[p].source_text) for p in shared),
                changed_hits=sum(lc[p].hit_count != rc[p].hit_count for p in shared),
                changed_rrf=sum(lc[p].rrf_score != rc[p].rrf_score for p in shared))
            if repetition:
                comparisons.append(comparison)
    storage.close()
    grouped = defaultdict(list)
    for r in records:
        grouped[(r['window'], r['channel'])].append(r)
    summary = {}
    for (window, channel), group in grouped.items():
        summary[f'{window}_{channel}'] = dict(
            first_mean_ms=sum(r['calls'][0]['ms'] for r in group) / len(group),
            refill_mean_ms=sum(sum(c['ms'] for c in r['calls'][1:]) for r in group) / len(group),
            refill_calls=sum(len(r['calls']) - 1 for r in group),
            refill_documents=sum(sum(c['added'] for c in r['calls'][1:]) for r in group))
    report = dict(dataset=dataset, rounds=args.rounds, first_windows=[80, 120],
                  refill_window=ranking_config.RECALL_OVERFETCH_LIMIT,
                  summary=summary, comparisons=comparisons, records=records)
    args.output.write_text(json.dumps(report, indent=2), encoding='utf-8')
    first = [c for c in comparisons if c['repetition'] == 1]
    print(json.dumps(dict(dataset=dataset, summary=summary,
        changed_passages=sum(c['changed_passage'] for c in first),
        changed_hit_counts=sum(c['changed_hits'] for c in first),
        changed_rrf_scores=sum(c['changed_rrf'] for c in first),
        changed_document_orders=sum(not c['document_order_equal'] for c in first))))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--rounds', type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.rounds <= 5:
        parser.error('--rounds must be between 1 and 5')
    with tempfile.TemporaryDirectory(prefix='semantix-recall-') as temp:
        db = Path(temp) / 'index'
        shutil.copytree(args.snapshot, db)
        run(args, db)
