"""Personalized PageRank (HippoRAG 2 style) over a bipartite entity/document graph.

Pure stdlib implementation (no NumPy/NetworkX): supports graphs
of thousands of Obsidian markdown notes, naturally dampening high-degree hub
nodes via weighted out-degree normalization and bridging unlinked terms via
optional embedding synonym edges.

Модуль — член пакета `charoite_graph`: импортирует только stdlib и членов пакета.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import math

DEFAULT_DAMPING = 0.85
DEFAULT_ITERATIONS = 12
DEFAULT_MIN_MASS = 1e-6
SYNONYM_THRESHOLD = 0.82
SYNONYM_WEIGHT_SCALE = 0.6
MAX_SYNONYMS_PER_NODE = 4
MAX_SYNONYM_NODES = 256


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sumprod(a, b) if hasattr(math, "sumprod") else sum(x * y for x, y in zip(a, b))


def _unit(vec: Sequence[float]) -> tuple[float, ...]:
    norm = math.sqrt(sum(x * x for x in vec))
    if norm <= 0.0:
        return ()
    return tuple(x / norm for x in vec)


def build_bipartite_graph(
    docs: Sequence[object],
    resolve_live: Callable[[str], object | None],
    extract_targets: Callable[[str], Sequence[str]],
    *,
    is_node: Callable[[str], bool] | None = None,
    vectors: Mapping[object, tuple[float, Sequence[Sequence[float]]]] | None = None,
    synonym_threshold: float = SYNONYM_THRESHOLD,
    max_synonyms_per_node: int = MAX_SYNONYMS_PER_NODE,
    max_synonym_nodes: int = MAX_SYNONYM_NODES,
    edge_weight: Callable[[str, str, str], float] | None = None,
) -> dict[str, list[tuple[str, float]]]:
    """Build a symmetric weighted adjacency map over live documents and nodes.

    Nodes are keyed by `doc.rel`. Explicit `[[wikilink]]` edges link documents
    bidirectionally (entity <-> meeting/document <-> entity), enabling 2-3 hop
    associative traversal. Optional `vectors` add cosine synonym edges between
    entity nodes that exceed `synonym_threshold`.
    """
    edges: dict[str, dict[str, float]] = {}

    def _add_edge(u: str, v: str, w: float) -> None:
        if u == v or w <= 0.0:
            return
        eu = edges.setdefault(u, {})
        if w > eu.get(v, 0.0):
            eu[v] = w
        ev = edges.setdefault(v, {})
        if w > ev.get(u, 0.0):
            ev[u] = w

    live_docs = [d for d in docs if not getattr(d, "stub_to", "")]
    live_rels = {d.rel for d in live_docs}
    for d in live_docs:
        src_rel: str = d.rel
        edges.setdefault(src_rel, {})
        for raw_target in extract_targets(d.text):
            hit = resolve_live(raw_target)
            if hit is None or getattr(hit, "stub_to", ""):
                continue
            dst_rel: str = hit.rel
            if dst_rel == src_rel or dst_rel not in live_rels:
                continue
            w = 1.0 if edge_weight is None else float(edge_weight(src_rel, dst_rel, raw_target))
            _add_edge(src_rel, dst_rel, w)

    if vectors and is_node is not None and max_synonyms_per_node > 0:
        node_vecs: list[tuple[str, tuple[float, ...]]] = []
        for d in live_docs:
            if not is_node(d.rel):
                continue
            entry = vectors.get(d.path)
            if entry is None:
                continue
            mt, vs = entry
            if mt != d.mtime or not vs:
                continue
            uvec = _unit(vs[0])
            if uvec:
                node_vecs.append((d.rel, uvec))
        # Bound pairwise synonym work without hub bias (deterministic path order)
        if max_synonym_nodes > 0 and len(node_vecs) > max_synonym_nodes:
            node_vecs.sort(key=lambda item: item[0])
            node_vecs = node_vecs[:max_synonym_nodes]
        n = len(node_vecs)
        if n >= 2:
            # Mutual top-K nearest neighbors: bounds BOTH outgoing and incoming synonym degree
            # to `max_synonyms_per_node`, preventing popular nodes from accumulating synonym hubs.
            top_links: list[list[tuple[float, int]]] = [[] for _ in range(n)]
            for i in range(n):
                rel_i, vi = node_vecs[i]
                len_i = len(vi)
                existing_i = edges.get(rel_i, {})
                for j in range(i + 1, n):
                    rel_j, vj = node_vecs[j]
                    if len(vj) != len_i or rel_j in existing_i:
                        continue
                    cos = _dot(vi, vj)
                    if cos >= synonym_threshold:
                        top_links[i].append((cos, j))
                        top_links[j].append((cos, i))
            top_sets: list[dict[int, float]] = []
            for cands in top_links:
                cands.sort(key=lambda item: (-item[0], node_vecs[item[1]][0]))
                top_sets.append({j: cos for cos, j in cands[:max_synonyms_per_node]})
            for i in range(n):
                rel_i = node_vecs[i][0]
                for j, cos in top_sets[i].items():
                    if i < j and i in top_sets[j]:
                        _add_edge(rel_i, node_vecs[j][0], SYNONYM_WEIGHT_SCALE * cos)

    return {
        node: sorted(nbrs.items(), key=lambda item: item[0])
        for node, nbrs in edges.items()
    }


def personalized_pagerank(
    adj: Mapping[str, Sequence[tuple[str, float]]],
    seeds: Mapping[str, float],
    *,
    damping: float = DEFAULT_DAMPING,
    iterations: int = DEFAULT_ITERATIONS,
    min_mass: float = DEFAULT_MIN_MASS,
) -> dict[str, float]:
    """Run power-iteration Personalized PageRank from weighted seed nodes.

    Returns a score map `node -> probability mass`. Nodes with high degree
    naturally dilute outgoing mass across all neighbors, preventing hub noise
    from dominating multi-hop results.
    """
    if not adj or not seeds or iterations <= 0:
        return {}
    valid_seeds = {
        node: float(weight)
        for node, weight in seeds.items()
        if node in adj and float(weight) > 0.0
    }
    if not valid_seeds:
        return {}
    seed_sum = sum(valid_seeds.values())
    teleport = {node: weight / seed_sum for node, weight in valid_seeds.items()}

    out_totals = {
        node: sum(w for _, w in nbrs if w > 0.0)
        for node, nbrs in adj.items()
    }
    ranks: dict[str, float] = dict(teleport)
    alpha = 1.0 - damping

    for _ in range(iterations):
        nxt: dict[str, float] = {node: alpha * mass for node, mass in teleport.items()}
        dangling_mass = 0.0
        for node, mass in ranks.items():
            if mass < min_mass:
                dangling_mass += mass
                continue
            total = out_totals.get(node, 0.0)
            if total <= 0.0:
                dangling_mass += mass
                continue
            share = damping * mass / total
            for nbr, weight in adj[node]:
                if weight <= 0.0:
                    continue
                nxt[nbr] = nxt.get(nbr, 0.0) + share * weight
        if dangling_mass > 0.0:
            bonus = damping * dangling_mass
            for node, mass in teleport.items():
                nxt[node] = nxt.get(node, 0.0) + bonus * mass
        ranks = nxt
    return ranks
