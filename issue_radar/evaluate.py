import math
from collections import Counter, defaultdict
from time import perf_counter
from typing import Optional

from .search import ALGORITHMS, SearchIndex, prepare
from .store import Snapshot


def percentile(values: list[float], fraction: float) -> Optional[float]:
    if not values:
        return None
    return sorted(values)[math.ceil(len(values) * fraction) - 1]


def evaluate(snapshot: Snapshot, repo: Optional[str], k: int, strict: bool) -> dict:
    issues = {issue.key: issue for issue in snapshot.issues if repo is None or issue.repo == repo}
    documents = defaultdict(list)
    for issue in issues.values():
        documents[issue.repo].append(prepare(issue))
    labels = defaultdict(set)
    for label in snapshot.labels:
        if repo is None or label.repo == repo:
            labels[label.repo, label.number].add(label.canonical_number)

    skipped = Counter()
    corpus_sizes = []
    ranks = {algorithm: [] for algorithm in ALGORITHMS}
    timings = {algorithm: [] for algorithm in ALGORITHMS}
    examples = []
    for key, canonical in sorted(labels.items()):
        query = issues.get(key)
        if query is None:
            skipped["query_missing"] += 1
            continue
        cutoff = query.created_at
        if strict and (not query.updated_at or query.updated_at > cutoff):
            skipped["query_text_not_verified_at_creation"] += 1
            continue
        eligible = [
            doc for doc in documents[query.repo]
            if doc.issue.created_at < cutoff and (
                not strict or (doc.issue.updated_at and doc.issue.updated_at <= cutoff)
            )
        ]
        if not canonical.intersection(doc.issue.number for doc in eligible):
            skipped["canonical_not_in_eligible_corpus"] += 1
            continue
        index = SearchIndex(eligible)
        corpus_sizes.append(len(eligible))
        example = {"repo": query.repo, "query": query.number, "canonical": sorted(canonical), "rank": {}}
        for algorithm in ALGORITHMS:
            start = perf_counter()
            found = index.search(query.title, query.body, limit=k, algorithm=algorithm)
            timings[algorithm].append((perf_counter() - start) * 1000)
            rank = next((position for position, item in enumerate(found, 1)
                         if item["number"] in canonical), None)
            ranks[algorithm].append(rank)
            example["rank"][algorithm] = rank
        examples.append(example)

    count = len(corpus_sizes)
    metrics = {}
    for algorithm, positions in ranks.items():
        hits = sum(position is not None for position in positions)
        latency = percentile(timings[algorithm], 0.95)
        metrics[algorithm] = {
            "hits": hits,
            "hit_rate": round(hits / count, 4) if count else None,
            "mrr": round(sum(1 / position for position in positions if position) / count, 4) if count else None,
            "p95_ms": round(latency, 4) if latency is not None else None,
        }
    return {
        "index_version": snapshot.version,
        "dataset": snapshot.dataset,
        "repositories": sorted({issue.repo for issue in issues.values()}),
        "mode": "strict" if strict else "snapshot",
        "k": k,
        "labeled_queries": len(labels),
        "evaluated": count,
        "skipped": dict(sorted(skipped.items())),
        "corpus_size": {"min": min(corpus_sizes, default=0), "max": max(corpus_sizes, default=0)},
        "algorithms": metrics,
        "examples": examples,
    }
