"""Hybrid Semantic Vector Search for AgentFrontier SemanticCache.

Combines:
  1. Optional dense neural embeddings (when an ``embedder`` is configured).
  2. Built-in zero-dependency Hybrid Vector Space:
     - Morphological lemmatization + canonical concept clustering
     - IDF-weighted unigram + bigram TF-IDF cosine similarity
     - Character 3-gram / 4-gram subword cosine similarity
     - Strict entity/ID/proper-name guardrail to prevent cross-entity collisions
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Callable, Iterable

_STOP_WORDS = {
    "the", "a", "an", "all", "please", "me", "my", "i", "we", "our", "you", "your",
    "for", "of", "in", "on", "to", "from", "by", "with", "and", "or", "is", "are",
    "was", "were", "be", "been", "being", "have", "has", "had", "do", "does", "did",
    "what", "which", "who", "whom", "where", "when", "why", "how", "that", "this",
    "these", "those", "any", "some", "if", "can", "could", "would", "should", "will",
    "there", "their", "them", "they", "it", "its", "about", "into", "against",
}

_CORE_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("find", "lookup", "look", "search", "retrieve", "fetch", "get", "show", "list", "display", "provide", "give", "pull"),
    ("discrepancy", "mismatch", "difference", "conflict", "variance", "error", "issue"),
    ("reconcile", "reconciliation", "compare", "comparison", "match", "audit", "verify", "check", "validate"),
    ("record", "records", "data", "detail", "details", "info", "information", "entry", "entries", "row", "rows", "table", "tables"),
    ("amount", "total", "sum", "count", "value"),
)


def _build_canonical_map(extra_groups: Iterable[tuple[str, ...]] = ()) -> dict[str, str]:
    cmap: dict[str, str] = {}
    for grp in (*_CORE_SYNONYM_GROUPS, *extra_groups):
        if not grp:
            continue
        canon = grp[0].lower()
        for w in grp:
            cmap[w.lower()] = canon
    return cmap


_DEFAULT_CANONICAL_MAP = _build_canonical_map()


def _lemmatize(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("ches", "shes", "xes", "zes", "sses")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    if len(word) > 5 and word.endswith("ing"):
        return word[:-3]
    if len(word) > 4 and word.endswith("ed"):
        return word[:-2]
    return word


def canonical_tokens(text: str, canonical_map: dict[str, str] | None = None) -> list[str]:
    cmap = canonical_map if canonical_map is not None else _DEFAULT_CANONICAL_MAP
    raw = re.findall(r"[a-z0-9_-]+", (text or "").lower())
    out: list[str] = []
    for w in raw:
        if w in _STOP_WORDS or len(w) <= 1:
            continue
        lem = _lemmatize(w)
        canon = cmap.get(w) or cmap.get(lem) or lem
        out.append(canon)
    return out


def entity_signature(text: str) -> tuple[frozenset[str], frozenset[str]]:
    """Extract strict ID/numeric literals and capitalized proper names / mid-sentence entity values."""
    ids = frozenset(re.findall(r"[a-z]+-\d+|\b\d+(?:\.\d+)?\b", (text or "").lower()))
    proper_pairs = re.findall(r"\b([A-Z][a-z]{2,}\s+[A-Z][a-z]{2,})\b", text or "")
    mid_caps = re.findall(r"(?<!^)\s+([A-Z][a-zA-Z0-9_-]{2,})\b", text or "")
    proper = frozenset(p.lower() for p in (*proper_pairs, *mid_caps))
    return ids, proper


def _ngrams(tokens: list[str], char_source: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    for t in tokens:
        counts[f"u:{t}"] += 1.0
    for i in range(len(tokens) - 1):
        counts[f"b:{tokens[i]}_{tokens[i + 1]}"] += 1.2
    cleaned = re.sub(r"\s+", " ", (char_source or "").lower().strip())
    for n in (3, 4):
        for i in range(max(0, len(cleaned) - n + 1)):
            counts[f"c{n}:{cleaned[i:i + n]}"] += 0.35
    return counts


def _cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(val * b.get(k, 0.0) for k, val in a.items())
    if dot <= 0.0:
        return 0.0
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


class HybridSemanticMatcher:
    """Computes deep multi-signal semantic similarity between natural-language queries."""

    def __init__(
        self,
        embedder: Callable[[str], list[float]] | None = None,
        threshold: float = 0.52,
        synonym_groups: Iterable[tuple[str, ...]] = (),
    ):
        self.embedder = embedder
        self.threshold = threshold
        self.canonical_map = _build_canonical_map(synonym_groups)
        self._doc_freq: Counter[str] = Counter()
        self._doc_count: int = 0

    def index_document(self, text: str) -> None:
        toks = canonical_tokens(text, self.canonical_map)
        feats = set(_ngrams(toks, " ".join(toks)).keys())
        self._doc_count += 1
        for f in feats:
            self._doc_freq[f] += 1

    def vectorize(self, text: str) -> tuple[dict[str, float], dict[str, float], set[str]]:
        toks = canonical_tokens(text, self.canonical_map)
        canon_str = " ".join(toks)
        raw_counts = _ngrams(toks, canon_str)
        n_docs = max(1, self._doc_count)
        word_vec: dict[str, float] = {}
        char_vec: dict[str, float] = {}
        for feat, tf in raw_counts.items():
            df = self._doc_freq.get(feat, 0)
            idf = 1.0 + math.log((1.0 + n_docs) / (1.0 + df))
            w = tf * idf
            if feat.startswith(("u:", "b:")):
                word_vec[feat] = w
            else:
                char_vec[feat] = w
        return word_vec, char_vec, set(toks)

    def similarity(self, query: str, candidate: str) -> tuple[float, str]:
        """Return ``(score, method)`` between ``0.0`` and ``1.0``."""
        if self.embedder is not None:
            try:
                vq = self.embedder(query)
                vc = self.embedder(candidate)
                dot = sum(x * y for x, y in zip(vq, vc))
                nq = math.sqrt(sum(x * x for x in vq))
                nc = math.sqrt(sum(y * y for y in vc))
                if nq > 0 and nc > 0:
                    return max(0.0, min(1.0, dot / (nq * nc))), "dense_embedding"
            except Exception:  # noqa: BLE001
                pass

        q_word, q_char, q_set = self.vectorize(query)
        c_word, c_char, c_set = self.vectorize(candidate)
        word_cos = _cosine(q_word, c_word)
        char_cos = _cosine(q_char, c_char)
        jaccard = (len(q_set & c_set) / len(q_set | c_set)) if (q_set and c_set) else 0.0
        score = 0.50 * word_cos + 0.30 * char_cos + 0.20 * jaccard
        return round(min(1.0, score), 4), "hybrid_tfidf_subword"

    def find_best(
        self,
        query: str,
        candidates: Iterable[tuple[str, Any]],
    ) -> tuple[float, str, Any | None]:
        """Find best matching candidate ``(candidate_text, payload)`` above ``self.threshold``."""
        q_ids, q_names = entity_signature(query)
        best_score = 0.0
        best_method = "miss"
        best_payload = None
        for cand_text, payload in candidates:
            c_ids, c_names = entity_signature(cand_text)
            if q_ids != c_ids or q_names != c_names:
                continue
            score, method = self.similarity(query, cand_text)
            if score >= self.threshold and score > best_score:
                best_score = score
                best_method = method
                best_payload = payload
        return best_score, best_method, best_payload
