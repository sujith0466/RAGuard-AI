"""Self-hosted Qdrant vector database provider implementation (`ADR-004`).

Implements `BaseVectorDBProvider` using `AsyncQdrantClient` with gRPC preference,
INT8 scalar quantization support (`ADR-M3-002`), exact payload indexing for multi-tenant
filtering (`ADR-M3-001`), and standardized domain error mapping (`VEC_xxx`).
"""

import asyncio
import time
from typing import Any
import weakref

from qdrant_client import AsyncQdrantClient
from qdrant_client.http import models as qdrant_models
import structlog

from backend.modules.vector.providers.base import BaseVectorDBProvider
from backend.modules.vector.schemas.errors import (
    CollectionNotFoundError,
    DimensionMismatchError,
    InvalidPayloadSchemaError,
    QdrantConnectionError,
)
from backend.modules.vector.schemas.payload import (
    CollectionConfigDTO,
    CollectionSummaryDTO,
    VectorPointDTO,
)
from backend.vector_db.client import get_qdrant_client
from backend.vector_db.metrics import QdrantMetrics

logger = structlog.get_logger(__name__)


class QdrantVectorDBProvider(BaseVectorDBProvider):
    """Concrete self-hosted Qdrant provider implementation (`ADR-004`)."""

    def __init__(self, client: AsyncQdrantClient | None = None) -> None:
        self._client = client
        self._initialized_collections: dict[str, int] = {}
        self._initialized_indexes: dict[str, set[str]] = {}
        self._init_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = weakref.WeakKeyDictionary()
        self._fallback_init_locks: dict[str, asyncio.Lock] = {}

    def _get_collection_init_lock(self, collection_name: str) -> asyncio.Lock:
        try:
            loop = asyncio.get_running_loop()
            locks_map = self._init_locks.setdefault(loop, {})
        except RuntimeError:
            locks_map = self._fallback_init_locks
        lock = locks_map.get(collection_name)
        if lock is None:
            lock = asyncio.Lock()
            locks_map[collection_name] = lock
        return lock

    @property
    def client(self) -> AsyncQdrantClient:
        """Return the active AsyncQdrantClient instance."""
        if self._client is not None:
            return self._client
        return get_qdrant_client()

    @property
    def provider_name(self) -> str:
        return "qdrant"

    async def check_connection(self) -> bool:
        """Check if the Qdrant connection is healthy."""
        try:
            # list_collections acts as a simple health check ping
            await self.client.get_collections()
            return True
        except Exception as e:
            logger.error("qdrant_health_check_failed", error=str(e))
            return False

    async def ensure_collection(self, config: CollectionConfigDTO) -> bool:
        """Ensure the target collection exists with exact dimension and quantization settings."""
        if self._initialized_collections.get(config.collection_name) == config.dimension:
            return True
        async with self._get_collection_init_lock(config.collection_name):
            if self._initialized_collections.get(config.collection_name) == config.dimension:
                return True
            return await self._ensure_collection_unlocked(config)

    async def _ensure_collection_unlocked(self, config: CollectionConfigDTO) -> bool:
        log = logger.bind(
            collection_name=config.collection_name, dimension=config.dimension
        )
        try:
            try:
                exists = await self.client.collection_exists(
                    collection_name=config.collection_name
                )
            except Exception as e:
                if "404" in str(e) or "Not Found" in str(e):
                    exists = False
                else:
                    raise
            if exists:
                log.debug("Target Qdrant collection already exists; verifying dimension")
                try:
                    col_info = await self.client.get_collection(
                        collection_name=config.collection_name
                    )
                    vec_params = col_info.config.params.vectors
                    existing_dim = getattr(vec_params, "size", None)
                    if existing_dim is not None and int(existing_dim) != int(config.dimension):
                        raise DimensionMismatchError(
                            f"Collection '{config.collection_name}' has dimension {existing_dim}, expected {config.dimension}."
                        )
                except DimensionMismatchError:
                    raise
                except Exception as ver_exc:
                    log.debug("Skipped live collection dimension check", error=str(ver_exc))
                self._initialized_collections[config.collection_name] = config.dimension
                return True

            log.info(
                "Creating new Qdrant collection with HNSW and INT8 scalar quantization"
            )
            distance_map = {
                "Cosine": qdrant_models.Distance.COSINE,
                "Dot": qdrant_models.Distance.DOT,
                "Euclidean": qdrant_models.Distance.EUCLID,
            }
            distance = distance_map.get(
                config.distance_metric, qdrant_models.Distance.COSINE
            )

            quantization_config = None
            if config.scalar_quantization:
                quantization_config = qdrant_models.ScalarQuantization(
                    scalar=qdrant_models.ScalarQuantizationConfig(
                        type=qdrant_models.ScalarType.INT8,
                        quantile=0.99,
                        always_ram=True,
                    )
                )

            await self.client.create_collection(
                collection_name=config.collection_name,
                vectors_config=qdrant_models.VectorParams(
                    size=config.dimension,
                    distance=distance,
                    on_disk=False,
                ),
                on_disk_payload=config.on_disk_payload,
                hnsw_config=qdrant_models.HnswConfigDiff(m=16, ef_construct=100),
                quantization_config=quantization_config,
            )
            QdrantMetrics.record_collection_creation()
            self._initialized_collections[config.collection_name] = config.dimension
            return True
        except DimensionMismatchError:
            raise
        except Exception as exc:
            if "already exists" in str(exc).lower():
                log.debug("Collection creation race condition: Collection already exists")
                self._initialized_collections[config.collection_name] = config.dimension
                return True
            log.error("Failed to ensure Qdrant collection topology", error=str(exc))
            raise QdrantConnectionError(
                message=f"Failed to verify or create collection '{config.collection_name}': {exc}",
                detail={"collection_name": config.collection_name, "error": str(exc)},
            ) from exc

    async def create_payload_indexes(
        self, collection_name: str, indexed_fields: list[str]
    ) -> bool:
        """Create keyword/datetime index structures on payload fields (`ADR-M3-001`) in parallel."""
        cached_fields = self._initialized_indexes.setdefault(collection_name, set())
        if all(f in cached_fields for f in indexed_fields):
            return True

        async with self._get_collection_init_lock(f"idx:{collection_name}"):
            cached_fields = self._initialized_indexes.setdefault(collection_name, set())
            pending_fields = [f for f in indexed_fields if f not in cached_fields]
            if not pending_fields:
                return True

            log = logger.bind(
                collection_name=collection_name, indexed_fields=pending_fields
            )

            async def _create_one(field: str) -> None:
                schema = (
                    qdrant_models.PayloadSchemaType.DATETIME
                    if field == "created_at"
                    else qdrant_models.PayloadSchemaType.KEYWORD
                )
                try:
                    await self.client.create_payload_index(
                        collection_name=collection_name,
                        field_name=field,
                        field_schema=schema,
                    )
                    QdrantMetrics.record_payload_index_creation()
                    cached_fields.add(field)
                except Exception as idx_exc:
                    if (
                        "already exists" in str(idx_exc).lower()
                        or "running" in str(idx_exc).lower()
                    ):
                        log.debug(
                            "Payload index already present or initializing", field=field
                        )
                        cached_fields.add(field)
                    else:
                        raise

            try:
                await asyncio.gather(*(_create_one(f) for f in pending_fields))
                return True
            except Exception as exc:
                log.error("Failed to create payload indexes in Qdrant", error=str(exc))
                raise QdrantConnectionError(
                    message=f"Failed to create payload indexes on '{collection_name}': {exc}",
                    detail={"collection_name": collection_name, "error": str(exc)},
                ) from exc

    async def upsert_points(
        self, collection_name: str, points: list[VectorPointDTO]
    ) -> int:
        """Batch upsert points into Qdrant collection with structured payload validation."""
        if not points:
            return 0

        log = logger.bind(collection_name=collection_name, points_count=len(points))
        try:
            qdrant_points = [
                qdrant_models.PointStruct(
                    id=str(p.point_id),
                    vector=p.vector,
                    payload=p.payload,
                )
                for p in points
            ]

            start = time.perf_counter()
            await self.client.upsert(
                collection_name=collection_name,
                points=qdrant_points,
                wait=True,
            )
            latency_ms = (time.perf_counter() - start) * 1000
            QdrantMetrics.record_upsert(latency_ms)

            log.debug("Successfully upserted point batch into Qdrant")
            return len(points)
        except Exception as exc:
            err_str = str(exc).lower()
            log.error("Qdrant point batch upsert failed", error=err_str)
            if "not found" in err_str:
                self._initialized_collections.pop(collection_name, None)
                self._initialized_indexes.pop(collection_name, None)
                raise CollectionNotFoundError(
                    message=f"Collection '{collection_name}' not found during batch upsert.",
                    detail={"collection_name": collection_name},
                ) from exc
            if (
                "dimension" in err_str
                or "size mismatch" in err_str
                or "wrong vector size" in err_str
            ):
                raise DimensionMismatchError(
                    message=f"Vector dimension mismatch when upserting into '{collection_name}': {exc}",
                    detail={"collection_name": collection_name, "error": str(exc)},
                ) from exc
            if "payload" in err_str or "schema" in err_str:
                raise InvalidPayloadSchemaError(
                    message=f"Payload schema violation during upsert: {exc}",
                    detail={"collection_name": collection_name, "error": str(exc)},
                ) from exc
            raise QdrantConnectionError(
                message=f"Qdrant connection or transport failure during point upsert: {exc}",
                detail={"collection_name": collection_name, "error": str(exc)},
            ) from exc

    def _build_filter_conditions(
        self, filter_conditions: dict[str, Any]
    ) -> list[qdrant_models.FieldCondition]:
        """Translate structured filter dict into Qdrant FieldConditions."""
        from backend.modules.vector.services.vector_service import RESERVED_PAYLOAD_FIELDS

        must_conditions: list[qdrant_models.FieldCondition] = []
        for key, value in filter_conditions.items():
            if value is None:
                continue
            if key == "document_ids" and isinstance(value, list):
                must_conditions.append(
                    qdrant_models.FieldCondition(
                        key="document_id",
                        match=qdrant_models.MatchAny(any=[str(v) for v in value])
                        if value
                        else qdrant_models.MatchValue(value="__never_match_empty_filter__"),
                    )
                )
            elif key == "source_types" and isinstance(value, list):
                must_conditions.append(
                    qdrant_models.FieldCondition(
                        key="source_type",
                        match=qdrant_models.MatchAny(any=[str(v) for v in value])
                        if value
                        else qdrant_models.MatchValue(value="__never_match_empty_filter__"),
                    )
                )
            elif key == "metadata_eq" and isinstance(value, dict):
                for mk, mv in value.items():
                    key_str = str(mk)
                    if key_str in RESERVED_PAYLOAD_FIELDS:
                        continue
                    must_conditions.append(
                        qdrant_models.FieldCondition(
                            key=key_str,
                            match=qdrant_models.MatchValue(value=mv),
                        )
                    )
            elif key == "metadata_contains" and isinstance(value, dict):
                for mk, mv in value.items():
                    key_str = str(mk)
                    if key_str in RESERVED_PAYLOAD_FIELDS:
                        continue
                    must_conditions.append(
                        qdrant_models.FieldCondition(
                            key=key_str,
                            match=qdrant_models.MatchText(text=str(mv)),
                        )
                    )
            elif key == "date_range" and isinstance(value, dict):
                start_dt = value.get("start")
                end_dt = value.get("end")
                if start_dt is not None or end_dt is not None:
                    must_conditions.append(
                        qdrant_models.FieldCondition(
                            key="created_at",
                            range=qdrant_models.DatetimeRange(gte=start_dt, lte=end_dt),
                        )
                    )
            elif isinstance(value, list):
                if value:
                    must_conditions.append(
                        qdrant_models.FieldCondition(
                            key=key,
                            match=qdrant_models.MatchAny(any=[str(v) for v in value]),
                        )
                    )
            else:
                must_conditions.append(
                    qdrant_models.FieldCondition(
                        key=key,
                        match=qdrant_models.MatchValue(value=value),
                    )
                )
        return must_conditions

    async def set_payload_by_filter(
        self,
        collection_name: str,
        payload: dict[str, Any],
        filter_conditions: dict[str, Any],
    ) -> int:
        """Update payload fields in-place for points matching filter conditions (`OPT-6`)."""
        if not payload or not filter_conditions:
            return 0

        must_conditions = self._build_filter_conditions(filter_conditions)
        if not must_conditions:
            return 0

        try:
            filter_selector = qdrant_models.FilterSelector(
                filter=qdrant_models.Filter(must=must_conditions)
            )
            result = await self.client.set_payload(
                collection_name=collection_name,
                payload=payload,
                points=filter_selector,
                wait=True,
            )
            return getattr(result, "operation_id", 1)
        except Exception as exc:
            err_str = str(exc).lower()
            if "not found" in err_str:
                self._initialized_collections.pop(collection_name, None)
                self._initialized_indexes.pop(collection_name, None)
                raise CollectionNotFoundError(
                    message=f"Collection '{collection_name}' not found during set_payload.",
                    detail={"collection_name": collection_name},
                ) from exc
            raise QdrantConnectionError(
                message=f"Qdrant failure during set_payload: {exc}",
                detail={"collection_name": collection_name, "error": str(exc)},
            ) from exc

    async def delete_payload_keys_by_filter(
        self,
        collection_name: str,
        keys: list[str],
        filter_conditions: dict[str, Any],
    ) -> int:
        """Delete specific payload keys in-place for points matching filter conditions (`P3-N14`)."""
        if not keys or not filter_conditions:
            return 0
        must_conditions = self._build_filter_conditions(filter_conditions)
        if not must_conditions:
            return 0
        try:
            filter_selector = qdrant_models.FilterSelector(
                filter=qdrant_models.Filter(must=must_conditions)
            )
            result = await self.client.delete_payload(
                collection_name=collection_name,
                keys=keys,
                points=filter_selector,
                wait=True,
            )
            return getattr(result, "operation_id", 1)
        except Exception as exc:
            err_str = str(exc).lower()
            if "not found" in err_str:
                self._initialized_collections.pop(collection_name, None)
                self._initialized_indexes.pop(collection_name, None)
                raise CollectionNotFoundError(
                    message=f"Collection '{collection_name}' not found during delete_payload.",
                    detail={"collection_name": collection_name},
                ) from exc
            raise QdrantConnectionError(
                message=f"Qdrant failure during delete_payload: {exc}",
                detail={"collection_name": collection_name, "error": str(exc)},
            ) from exc

    async def get_sample_payload_keys_by_filter(
        self,
        collection_name: str,
        filter_conditions: dict[str, Any],
    ) -> set[str]:
        """Return payload keys present on the first matching point, or empty set."""
        must_conditions = self._build_filter_conditions(filter_conditions)
        if not must_conditions:
            return set()
        try:
            records, _ = await self.client.scroll(
                collection_name=collection_name,
                scroll_filter=qdrant_models.Filter(must=must_conditions),
                limit=1,
                with_payload=True,
                with_vectors=False,
            )
            if records and getattr(records[0], "payload", None):
                return set(records[0].payload.keys())
            return set()
        except Exception:
            return set()

    async def delete_points_by_filter(
        self,
        collection_name: str,
        filter_conditions: dict[str, Any],
    ) -> int:
        """Delete points matching exact payload keyword conditions (`ADR-M3-001`)."""
        if not filter_conditions:
            return 0

        log = logger.bind(collection_name=collection_name, filter=filter_conditions)
        try:
            must_conditions = self._build_filter_conditions(filter_conditions)
            if not must_conditions:
                return 0
            filter_selector = qdrant_models.FilterSelector(
                filter=qdrant_models.Filter(must=must_conditions)
            )

            result = await self.client.delete(
                collection_name=collection_name,
                points_selector=filter_selector,
                wait=True,
            )
            log.info("Successfully deleted points matching payload filter conditions")
            return getattr(result, "operation_id", 1)
        except Exception as exc:
            err_str = str(exc).lower()
            log.error("Failed to delete points by payload filter", error=err_str)
            if "not found" in err_str:
                self._initialized_collections.pop(collection_name, None)
                self._initialized_indexes.pop(collection_name, None)
                raise CollectionNotFoundError(
                    message=f"Collection '{collection_name}' not found during point deletion.",
                    detail={"collection_name": collection_name},
                ) from exc
            raise QdrantConnectionError(
                message=f"Qdrant failure during point deletion by filter: {exc}",
                detail={"collection_name": collection_name, "error": str(exc)},
            ) from exc

    async def get_collection_info(self, collection_name: str) -> CollectionSummaryDTO:
        """Fetch summary health metrics and point counts for a target collection."""
        try:
            info = await self.client.get_collection(collection_name=collection_name)
            dimension = 0
            if info.config and info.config.params and info.config.params.vectors:
                vec_config = info.config.params.vectors
                if isinstance(vec_config, qdrant_models.VectorParams):
                    dimension = vec_config.size or 0
                elif isinstance(vec_config, dict):
                    # Multi-vector config or dict representation
                    first_val = next(iter(vec_config.values())) if vec_config else None
                    if isinstance(first_val, qdrant_models.VectorParams):
                        dimension = first_val.size or 0
                    elif isinstance(first_val, dict):
                        dimension = first_val.get("size", 0)

            return CollectionSummaryDTO(
                collection_name=collection_name,
                points_count=info.points_count or 0,
                indexed_vectors_count=info.indexed_vectors_count or 0,
                status=str(
                    info.status.name if hasattr(info.status, "name") else info.status
                ),
                vector_dimension=dimension,
            )
        except Exception as exc:
            err_str = str(exc).lower()
            if "not found" in err_str or "doesn't exist" in err_str:
                self._initialized_collections.pop(collection_name, None)
                self._initialized_indexes.pop(collection_name, None)
                raise CollectionNotFoundError(
                    message=f"Collection '{collection_name}' does not exist in Qdrant cluster.",
                    detail={"collection_name": collection_name},
                ) from exc
            raise QdrantConnectionError(
                message=f"Failed to retrieve collection info for '{collection_name}': {exc}",
                detail={"collection_name": collection_name, "error": str(exc)},
            ) from exc

    async def search_points(
        self,
        collection_name: str,
        query_vector: list[float],
        filter_conditions: dict[str, Any],
        limit: int = 50,
        offset: int | None = None,
    ) -> list[dict[str, Any]]:
        """Search for approximate nearest neighbors in Qdrant with exact payload filtering and pagination offset."""
        log = logger.bind(
            collection_name=collection_name, filter=filter_conditions, limit=limit, offset=offset
        )
        try:
            must_conditions = self._build_filter_conditions(filter_conditions)
            filter_selector = (
                qdrant_models.Filter(must=must_conditions) if must_conditions else None
            )

            start = time.perf_counter()
            results = await self.client.search(
                collection_name=collection_name,
                query_vector=query_vector,
                query_filter=filter_selector,
                limit=limit,
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
            latency_ms = (time.perf_counter() - start) * 1000
            QdrantMetrics.record_search(latency_ms)

            candidates: list[dict[str, Any]] = []
            for hit in results:
                candidates.append(
                    {
                        "point_id": str(hit.id),
                        "score": float(hit.score),
                        "payload": hit.payload or {},
                    }
                )
            log.debug(
                "Successfully executed dense search in Qdrant",
                hits_count=len(candidates),
            )
            return candidates
        except Exception as exc:
            err_str = str(exc).lower()
            log.error("Failed to execute dense search in Qdrant", error=err_str)
            if "not found" in err_str or "doesn't exist" in err_str:
                self._initialized_collections.pop(collection_name, None)
                self._initialized_indexes.pop(collection_name, None)
                raise CollectionNotFoundError(
                    message=f"Collection '{collection_name}' not found during point search.",
                    detail={"collection_name": collection_name},
                ) from exc
            raise QdrantConnectionError(
                message=f"Qdrant failure during point search: {exc}",
                detail={"collection_name": collection_name, "error": str(exc)},
            ) from exc
