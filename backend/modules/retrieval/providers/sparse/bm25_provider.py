"""BM25 Sparse Keyword Search Provider (`BM25SparseSearchProvider`).

Implements Okapi BM25 ranking algorithm with multi-tenant isolation,
memory-bounded LRU tenant caching (`max_tenants=500`), and tokenized term frequency
matching to satisfy exact term recall requirements.
"""

from collections import Counter, OrderedDict
from datetime import datetime, timezone
import math
import re
from typing import TYPE_CHECKING, Any
from uuid import UUID

from structlog import get_logger

from backend.modules.retrieval.providers.sparse.base import BaseSparseSearchProvider
from backend.modules.retrieval.schemas.errors import SparseIndexNotFoundError
from backend.modules.retrieval.schemas.retrieval_dto import CandidatePointDTO

if TYPE_CHECKING:
    from backend.modules.chunking.models.chunk import DocumentChunk

logger = get_logger(__name__)

# Basic English stopword set for token normalization
STOPWORDS: set[str] = {
    "a",
    "about",
    "above",
    "after",
    "again",
    "against",
    "all",
    "am",
    "an",
    "and",
    "any",
    "are",
    "aren't",
    "as",
    "at",
    "be",
    "because",
    "been",
    "before",
    "being",
    "below",
    "between",
    "both",
    "but",
    "by",
    "can",
    "cannot",
    "could",
    "did",
    "do",
    "does",
    "doing",
    "down",
    "during",
    "each",
    "few",
    "for",
    "from",
    "further",
    "had",
    "has",
    "have",
    "having",
    "he",
    "her",
    "here",
    "hers",
    "herself",
    "him",
    "himself",
    "his",
    "how",
    "i",
    "if",
    "in",
    "into",
    "is",
    "it",
    "its",
    "itself",
    "me",
    "more",
    "most",
    "my",
    "myself",
    "no",
    "nor",
    "not",
    "of",
    "off",
    "on",
    "once",
    "only",
    "or",
    "other",
    "our",
    "ours",
    "ourselves",
    "out",
    "over",
    "own",
    "same",
    "she",
    "should",
    "so",
    "some",
    "such",
    "than",
    "that",
    "the",
    "their",
    "theirs",
    "them",
    "themselves",
    "then",
    "there",
    "these",
    "they",
    "this",
    "those",
    "through",
    "to",
    "too",
    "under",
    "until",
    "up",
    "very",
    "was",
    "we",
    "were",
    "what",
    "when",
    "where",
    "which",
    "while",
    "who",
    "whom",
    "why",
    "with",
    "would",
    "you",
    "your",
    "yours",
    "yourself",
}


def tokenize(text: str) -> list[str]:
    """Tokenize and normalize text into lowercase alphanumeric terms excluding stopwords."""
    if not text:
        return []
    terms = re.findall(r"\b[a-z0-9_]{2,}\b", text.lower())
    return [t for t in terms if t not in STOPWORDS]


class _TenantBM25Index:
    """In-memory Okapi BM25 index for a specific tenant namespace."""

    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self.version: int = 0
        self.documents: dict[UUID, dict[str, Any]] = {}
        self.doc_term_counts: dict[UUID, Counter[str]] = {}
        self.doc_lengths: dict[UUID, int] = {}
        self.doc_term_freqs: dict[str, int] = {}
        self.inverted_index: dict[str, dict[UUID, int]] = {}
        self._total_doc_length: int = 0
        self.avgdl: float = 0.0

    def add_document(
        self,
        chunk_id: UUID,
        document_id: UUID,
        document_version_id: UUID,
        tenant_id: str,
        content: str,
        metadata: dict[str, Any],
    ) -> None:
        """Index or re-index a document chunk."""
        if chunk_id in self.documents:
            self.remove_document(chunk_id)

        tokens = tokenize(content)
        length = len(tokens)
        counts = Counter(tokens)

        self.documents[chunk_id] = {
            "chunk_id": chunk_id,
            "document_id": document_id,
            "document_version_id": document_version_id,
            "tenant_id": tenant_id,
            "content": content,
            "metadata": metadata,
        }
        self.doc_term_counts[chunk_id] = counts
        self.doc_lengths[chunk_id] = length
        self._total_doc_length += length

        for term, tf in counts.items():
            self.doc_term_freqs[term] = self.doc_term_freqs.get(term, 0) + 1
            postings = self.inverted_index.get(term)
            if postings is None:
                self.inverted_index[term] = {chunk_id: tf}
            else:
                postings[chunk_id] = tf

        self._recompute_avgdl()

    def remove_document(self, chunk_id: UUID) -> bool:
        """Remove a document chunk from the index."""
        if chunk_id not in self.documents:
            return False

        counts = self.doc_term_counts.pop(chunk_id, Counter())
        for term in counts.keys():
            if term in self.doc_term_freqs:
                self.doc_term_freqs[term] -= 1
                if self.doc_term_freqs[term] <= 0:
                    self.doc_term_freqs.pop(term, None)
            postings = self.inverted_index.get(term)
            if postings is not None:
                postings.pop(chunk_id, None)
                if not postings:
                    self.inverted_index.pop(term, None)

        removed_len = self.doc_lengths.pop(chunk_id, 0)
        self._total_doc_length = max(0, self._total_doc_length - removed_len)
        self.documents.pop(chunk_id, None)
        self._recompute_avgdl()
        return True

    def _recompute_avgdl(self) -> None:
        if not self.doc_lengths:
            self.avgdl = 0.0
        else:
            self.avgdl = self._total_doc_length / len(self.doc_lengths)

    @staticmethod
    def _matches_filters(doc_info: dict[str, Any], filters: dict[str, Any]) -> bool:
        meta = doc_info.get("metadata") or {}
        source_types = filters.get("source_types")
        if source_types is not None:
            if not source_types or meta.get("source_type") not in set(str(s) for s in source_types):
                return False

        date_range = filters.get("date_range")
        if isinstance(date_range, dict):
            raw_created = meta.get("created_at")
            if not raw_created:
                return False
            try:
                def _norm_utc(dt: datetime) -> datetime:
                    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)

                created_dt = _norm_utc(
                    raw_created if isinstance(raw_created, datetime) else datetime.fromisoformat(str(raw_created).replace("Z", "+00:00"))
                )
                start_dt = date_range.get("start")
                end_dt = date_range.get("end")
                if start_dt is not None:
                    s_dt = _norm_utc(
                        start_dt if isinstance(start_dt, datetime) else datetime.fromisoformat(str(start_dt).replace("Z", "+00:00"))
                    )
                    if created_dt < s_dt:
                        return False
                if end_dt is not None:
                    e_dt = _norm_utc(
                        end_dt if isinstance(end_dt, datetime) else datetime.fromisoformat(str(end_dt).replace("Z", "+00:00"))
                    )
                    if created_dt > e_dt:
                        return False
            except Exception:
                return False

        from backend.modules.vector.services.vector_service import RESERVED_PAYLOAD_FIELDS

        metadata_eq = filters.get("metadata_eq")
        if isinstance(metadata_eq, dict):
            for k, v in metadata_eq.items():
                if str(k) in RESERVED_PAYLOAD_FIELDS:
                    continue
                if k not in meta:
                    return False
                actual = meta[k]
                if isinstance(actual, bool) or isinstance(v, bool):
                    if not (isinstance(actual, bool) and isinstance(v, bool) and actual == v):
                        return False
                elif actual != v:
                    return False

        metadata_contains = filters.get("metadata_contains")
        if isinstance(metadata_contains, dict):
            for k, v in metadata_contains.items():
                if str(k) in RESERVED_PAYLOAD_FIELDS:
                    continue
                if k not in meta or meta[k] is None:
                    return False
                if str(v).lower() not in str(meta[k]).lower():
                    return False

        return True

    def score(
        self,
        query_tokens: list[str],
        document_ids: set[UUID] | None = None,
        filters: dict[str, Any] | None = None,
    ) -> list[tuple[UUID, float]]:
        """Compute BM25 scores across matching posting-list candidates for unique query tokens."""
        N = len(self.documents)
        if N == 0 or not query_tokens:
            return []
        if document_ids is not None and len(document_ids) == 0:
            return []

        unique_tokens = list(dict.fromkeys(query_tokens))
        idfs: dict[str, float] = {}
        candidate_scores: dict[UUID, float] = {}
        avgdl = max(self.avgdl, 1e-6)

        for term in unique_tokens:
            postings = self.inverted_index.get(term)
            if not postings:
                continue
            df = self.doc_term_freqs.get(term, 0)
            idf = max(math.log((N - df + 0.5) / (df + 0.5) + 1.0), 0.0)
            if idf == 0.0:
                continue
            idfs[term] = idf

            for chunk_id, tf in postings.items():
                doc_info = self.documents[chunk_id]
                if document_ids is not None and doc_info["document_id"] not in document_ids:
                    continue
                if filters and not self._matches_filters(doc_info, filters):
                    continue
                doc_len = self.doc_lengths[chunk_id]
                numerator = tf * (self.k1 + 1.0)
                denominator = tf + self.k1 * (1.0 - self.b + self.b * (doc_len / avgdl))
                candidate_scores[chunk_id] = candidate_scores.get(chunk_id, 0.0) + idf * (numerator / denominator)

        scores = [(cid, sc) for cid, sc in candidate_scores.items() if sc > 0.0]
        scores.sort(key=lambda x: x[1], reverse=True)
        return scores


class BM25SparseSearchProvider(BaseSparseSearchProvider):
    """In-memory Okapi BM25 sparse keyword search provider (`ADR-005`).

    RET-003 Architectural Policy & Limitation:
    Maintains inverted term-frequency indices in-memory within the local Python process.
    In multi-worker deployments (e.g. multi-process Uvicorn workers or distributed Celery worker pods),
    inverted indices are partitioned in-process and do not synchronize state across process boundaries
    without an external shared sparse search service (such as Elasticsearch, OpenSearch, or Qdrant sparse).
    When running in multi-worker environments, a warning is logged at initialization.
    """

    def __init__(
        self,
        max_tenants: int = 500,
        k1: float = 1.5,
        b: float = 0.75,
    ) -> None:
        self.max_tenants = max_tenants
        self.k1 = k1
        self.b = b
        self._indices: OrderedDict[str, _TenantBM25Index] = OrderedDict()

        # RET-003: Check for multi-worker concurrency and log operational boundary warning
        import os
        try:
            web_workers = int(os.getenv("WEB_CONCURRENCY", "1") or "1")
        except ValueError:
            web_workers = 1
        try:
            celery_workers = int(os.getenv("CELERY_CONCURRENCY", "1") or "1")
        except ValueError:
            celery_workers = 1

        if web_workers > 1 or celery_workers > 1:
            logger.warning(
                "RET-003: In-memory BM25 sparse search provider detected multi-worker configuration. "
                "In-memory inverted indices are partitioned per-process and do not share state across process boundaries. "
                "Ensure tenant stickiness or deploy centralized sparse indexing for cross-worker consistency.",
                web_concurrency=web_workers,
                celery_concurrency=celery_workers,
            )

    def _get_or_create_index(self, tenant_id: str) -> _TenantBM25Index:
        if tenant_id in self._indices:
            self._indices.move_to_end(tenant_id)
            return self._indices[tenant_id]

        if len(self._indices) >= self.max_tenants:
            evicted_tenant, _ = self._indices.popitem(last=False)
            logger.info(
                "Evicted LRU tenant sparse index", evicted_tenant=evicted_tenant
            )

        idx = _TenantBM25Index(k1=self.k1, b=self.b)
        self._indices[tenant_id] = idx
        return idx

    async def index_chunks(
        self, tenant_id: str, chunks: list["DocumentChunk"], version: int = 0
    ) -> int:
        """Index a batch of DocumentChunk objects for a tenant."""
        idx = self._get_or_create_index(tenant_id)
        if version > 0:
            idx.version = version
        indexed_count = 0

        for chunk in chunks:
            if str(chunk.tenant_id) != str(tenant_id):
                continue
            doc_obj = getattr(chunk, "document", None)
            extra_meta: dict[str, Any] = {}
            chunk_meta = getattr(chunk, "metadata_json", None)
            if isinstance(chunk_meta, dict):
                extra_meta.update(chunk_meta)
            if doc_obj is not None:
                from backend.modules.vector.services.vector_service import RESERVED_PAYLOAD_FIELDS

                user_meta = getattr(doc_obj, "user_metadata", None)
                if isinstance(user_meta, dict):
                    for uk, uv in user_meta.items():
                        if str(uk) not in RESERVED_PAYLOAD_FIELDS:
                            extra_meta[str(uk)] = uv
                if getattr(doc_obj, "source_type", None):
                    raw_st = doc_obj.source_type
                    extra_meta["source_type"] = raw_st.value if hasattr(raw_st, "value") else str(raw_st)
                if getattr(doc_obj, "created_at", None):
                    extra_meta["created_at"] = doc_obj.created_at.isoformat() if hasattr(doc_obj.created_at, "isoformat") else str(doc_obj.created_at)
                if getattr(doc_obj, "filename", None):
                    extra_meta["title"] = doc_obj.filename
                if getattr(doc_obj, "source_url", None):
                    extra_meta["source_url"] = doc_obj.source_url
            elif getattr(chunk, "created_at", None):
                extra_meta["created_at"] = chunk.created_at.isoformat() if hasattr(chunk.created_at, "isoformat") else str(chunk.created_at)

            metadata = {
                **extra_meta,
                "chunk_index": getattr(chunk, "chunk_index", 0),
                "strategy_used": getattr(chunk, "strategy_used", "unknown"),
                "token_count": getattr(chunk, "token_count", 0),
            }
            if getattr(chunk, "page_numbers", None) is not None:
                metadata["page_numbers"] = chunk.page_numbers
            if getattr(chunk, "section_path", None) is not None:
                metadata["section_path"] = chunk.section_path
            idx.add_document(
                chunk_id=chunk.id,
                document_id=chunk.document_id,
                document_version_id=chunk.document_version_id,
                tenant_id=tenant_id,
                content=chunk.content,
                metadata=metadata,
            )
            indexed_count += 1

        logger.debug(
            "Indexed chunks into BM25 sparse index",
            tenant_id=tenant_id,
            indexed_count=indexed_count,
            total_tenant_docs=len(idx.documents),
        )
        return indexed_count

    async def search_keywords(
        self,
        tenant_id: str,
        query: str,
        limit: int = 50,
        document_ids: set[UUID] | None = None,
        filters: dict[str, Any] | None = None,
    ) -> list[CandidatePointDTO]:
        """Execute BM25 keyword matching for a tenant namespace."""
        if tenant_id not in self._indices:
            # If tenant index is not initialized in memory, raise RET_002 per taxonomy
            raise SparseIndexNotFoundError(
                f"Sparse BM25 index for tenant '{tenant_id}' is not initialized or found (`RET_002`)."
            )

        idx = self._indices[tenant_id]
        self._indices.move_to_end(tenant_id)

        query_tokens = tokenize(query)
        if not query_tokens:
            return []

        scored_pairs = idx.score(query_tokens, document_ids=document_ids, filters=filters)
        top_pairs = scored_pairs[:limit]

        candidates: list[CandidatePointDTO] = []
        for rank, (chunk_id, score) in enumerate(top_pairs, start=1):
            doc = idx.documents[chunk_id]
            candidate = CandidatePointDTO(
                chunk_id=chunk_id,
                document_id=doc["document_id"],
                document_version_id=doc["document_version_id"],
                tenant_id=doc["tenant_id"],
                content=doc["content"],
                score=round(float(score), 6),
                source="sparse",
                rank=rank,
                metadata=doc["metadata"],
            )
            candidates.append(candidate)

        return candidates

    async def remove_document_chunks(self, tenant_id: str, document_id: str) -> int:
        """Remove all chunks associated with a document_id from the tenant index."""
        if tenant_id not in self._indices:
            return 0

        idx = self._indices[tenant_id]
        to_remove = [
            cid
            for cid, doc in idx.documents.items()
            if str(doc["document_id"]) == str(document_id)
        ]
        removed_count = 0
        for cid in to_remove:
            if idx.remove_document(cid):
                removed_count += 1

        return removed_count
