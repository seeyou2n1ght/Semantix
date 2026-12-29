# Semantix project status

The plugin and engine both declare version `0.19.2`. The plugin now recommends an engine update when the running version is older than `0.19.1`. Users already on engine `0.19.1` can update just the plugin. For published changes, see the [release history](https://github.com/seeyou2n1ght/Semantix/releases).

## Retrieval and indexing

- Vector search now uses exact cosine distance within each vault. Existing approximate indexes stay on disk. A large vault may take longer to search.
- Focus can retrieve a matching passage from each selected bridge note even when one long note has many matching chunks. Incomplete bridge retrieval produces a warning.
- Searches reuse complete reranking batches. CUDA query embeddings keep single queries separate from whole-note batches. A newer search can cancel pending work for the same vault.
- Compatible CUDA and CPU models can reuse a recorded computation. Each path checks its output against ordinary inference before use. See the [engine settings](../README.md#engine-environment-variables) for opt-out switches.

## Verification and open questions

See [retrieval measurements and reproduction steps](../benchmarks/README.md) and the [project checks](../AGENTS.md#verification-single-source-of-truth). These checks use temporary databases.

- The bilingual test corpus still contains false positives. Real-vault relevance, especially for Discover, needs human labels before changing thresholds.
- Large synthetic vector tests measure candidate order. They do not predict latency for a particular vault or user workload.
- Desktop checks remain open for preview positioning and highlighting across themes, keyword dismissal, status and diagnostics, sleep and resume, and idle GPU memory release.
