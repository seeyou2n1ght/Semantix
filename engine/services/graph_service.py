"""Lightweight vault-scoped in-memory knowledge graph for 3rd-channel bridge recall (<0.5ms)."""
import logging
import os
import threading
from collections import Counter, defaultdict
from typing import Dict, Iterable, List, Optional, Set, Tuple

logger = logging.getLogger("semantix")


def _norm_path(p: str) -> str:
    return os.path.splitext(p)[0].replace("\\", "/").strip("/").lower()


def _base_name(p: str) -> str:
    return os.path.splitext(os.path.basename(p))[0].lower()


def _top_level_dir(p: str) -> str:
    d = os.path.dirname(p).replace("\\", "/").strip("/")
    return d.split("/")[0] if d else ""


class _VaultGraph:
    def __init__(self) -> None:
        self.doc_count: int = 0
        self.link_to_paths: Dict[str, Set[str]] = defaultdict(set)
        self.base_to_paths: Dict[str, Set[str]] = defaultdict(set)
        self.tag_to_paths: Dict[str, Set[str]] = defaultdict(set)
        self.path_to_tld: Dict[str, str] = {}
        self.hub_targets: Set[str] = set()
        self.rare_tags: Set[str] = set()
        self.has_multi_tld: bool = False
        self.max_link_df: int = 20
        self.max_tag_df: int = 4


class VaultGraphService:
    """
    Maintains a lazy, vault-isolated in-memory link & tag adjacency index built directly
    from existing LanceDB metadata (zero schema changes). Used in Focus mode as a 3rd recall
    channel to surface 2-hop co-cited and rare cross-folder tag bridge notes for Discover.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._graphs: Dict[str, _VaultGraph] = {}

    def invalidate(self, vault_id: Optional[str] = None) -> None:
        with self._lock:
            if vault_id is None:
                self._graphs.clear()
            else:
                self._graphs.pop(vault_id, None)

    def _build_graph(self, storage, vault_id: str) -> _VaultGraph:
        g = _VaultGraph()
        table = getattr(storage, "table", None)
        if table is None:
            return g
        try:
            if table.count_rows() == 0:
                return g
            escaped = storage._escape_sql_string(vault_id)
            arrow_tbl = (
                table.search()
                .where(f"vault_id = '{escaped}'")
                .select(["path", "links", "tags"])
                .limit(None)
                .to_arrow()
            )
            if arrow_tbl.num_rows == 0:
                return g
            paths_col = arrow_tbl.column("path").to_pylist()
            links_col = arrow_tbl.column("links").to_pylist()
            tags_col = arrow_tbl.column("tags").to_pylist()

            seen_paths: Set[str] = set()
            for path, links, tags in zip(paths_col, links_col, tags_col):
                if not path or path in seen_paths:
                    continue
                seen_paths.add(path)
                g.path_to_tld[path] = _top_level_dir(path)
                for raw_link in links or ():
                    if not raw_link:
                        continue
                    norm = _norm_path(str(raw_link))
                    if norm:
                        g.link_to_paths[norm].add(path)
                    base = _base_name(str(raw_link))
                    if base:
                        g.base_to_paths[base].add(path)
                for raw_tag in tags or ():
                    tag = str(raw_tag).lstrip("#").strip().lower()
                    if tag:
                        g.tag_to_paths[tag].add(path)
            g.doc_count = len(seen_paths)
            g.max_link_df = max(20, int(g.doc_count * 0.20))
            g.max_tag_df = max(4, int(g.doc_count * 0.20))
            if g.doc_count >= 5:
                for norm, peers in g.link_to_paths.items():
                    if len(peers) > g.max_link_df:
                        g.hub_targets.add(norm)
                for base, peers in g.base_to_paths.items():
                    if len(peers) > g.max_link_df:
                        g.hub_targets.add(base)
            g.rare_tags = {
                tag for tag, peers in g.tag_to_paths.items() if 0 < len(peers) <= g.max_tag_df
            }
            tlds = {tld for tld in g.path_to_tld.values() if tld}
            g.has_multi_tld = len(tlds) >= 2
        except Exception as e:
            logger.debug("Graph build skipped for vault %s: %s", vault_id, e)
        return g

    def _get_graph(self, storage, vault_id: str) -> _VaultGraph:
        with self._lock:
            g = self._graphs.get(vault_id)
            if g is not None:
                return g
        built = self._build_graph(storage, vault_id)
        with self._lock:
            self._graphs[vault_id] = built
        return built

    def get_vault_signal_stats(self, storage, vault_id: str) -> Tuple[Set[str], Set[str], bool]:
        """Return precomputed Vault-scoped O(1) graph signal stats: (hub_targets, rare_tags, has_multi_tld)."""
        g = self._get_graph(storage, vault_id)
        if g.doc_count < 2:
            return set(), set(), False
        return g.hub_targets, g.rare_tags, g.has_multi_tld

    def find_bridge_paths(
        self,
        storage,
        vault_id: str,
        *,
        current_path: Optional[str] = None,
        current_links: Optional[Iterable[str]] = None,
        current_tags: Optional[Iterable[str]] = None,
        exclude_paths: Optional[Iterable[str]] = None,
        already_recalled: Optional[Set[str]] = None,
        limit: int = 6,
    ) -> List[Tuple[str, float]]:
        """
        Return up to `limit` bridge note paths scored by non-hub 2-hop co-citation and rare tags.
        Strictly scoped to `vault_id` and respects exclusions.
        """
        if limit <= 0 or (not current_links and not current_tags):
            return []
        g = self._get_graph(storage, vault_id)
        if g.doc_count < 2:
            return []

        excluded: Set[str] = set(exclude_paths or ())
        if current_path:
            excluded.add(current_path)
        if already_recalled:
            excluded |= already_recalled

        curr_tld = _top_level_dir(current_path) if current_path else ""
        scores: Counter = Counter()

        # 1. 2-hop co-citation bridges (highest signal; filter ubiquitous hub targets)
        direct_norm_targets: Set[str] = set()
        for raw_link in current_links or ():
            if not raw_link:
                continue
            norm = _norm_path(str(raw_link))
            if norm:
                direct_norm_targets.add(norm)
                peers = g.link_to_paths.get(norm)
                if peers and len(peers) <= g.max_link_df:
                    for peer in peers:
                        if peer not in excluded and _norm_path(peer) not in direct_norm_targets:
                            tie = 0.2 if (g.has_multi_tld and curr_tld and g.path_to_tld.get(peer, "") != curr_tld) else 0.0
                            scores[peer] += 2.0 + tie
            if "/" not in str(raw_link).replace("\\", "/"):
                base = _base_name(str(raw_link))
                peers = g.base_to_paths.get(base)
                if peers and len(peers) <= g.max_link_df:
                    for peer in peers:
                        if peer not in excluded and _base_name(peer) != base:
                            scores[peer] += 1.5

        # 2. Rare shared tag bridges (directory-agnostic; ignore ubiquitous tags appearing in >20% of vault)
        for raw_tag in current_tags or ():
            tag = str(raw_tag).lstrip("#").strip().lower()
            if not tag or tag not in g.rare_tags:
                continue
            peers = g.tag_to_paths.get(tag)
            if not peers:
                continue
            for peer in peers:
                if peer in excluded:
                    continue
                tie = 0.2 if (g.has_multi_tld and curr_tld and g.path_to_tld.get(peer, "") and g.path_to_tld.get(peer, "") != curr_tld) else 0.0
                scores[peer] += 1.0 + tie

        if not scores:
            return []
        return sorted(scores.items(), key=lambda hit: (-hit[1], hit[0]))[:limit]


vault_graph_service = VaultGraphService()
