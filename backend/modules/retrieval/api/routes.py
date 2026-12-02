"""Hybrid Retrieval REST API routes (`/api/v1/retrieval`).

Provides endpoints for executing production hybrid search queries (`POST /search`),
inspecting comparative multi-stage results in developer sandbox (`POST /sandbox`),
and monitoring tenant KPIs and query audit history (`GET /metrics`, `GET /history`).
"""

import uuid

from fastapi import APIRouter, Depends, Header, Query, Request, status
from structlog import get_logger

from backend.api.v1.schemas.common import ResponseMetadata, SuccessResponse
from backend.core.dependencies.rate_limit import RateLimit
from backend.modules.retrieval.api.dependencies import (
    get_retrieval_orchestrator,
    get_retrieval_repository,
    resolve_tenant,
)
from backend.modules.retrieval.repositories.retrieval_repository import RetrievalRepository
from backend.modules.retrieval.schemas.errors import RetrievalErrorCode
from backend.modules.retrieval.schemas.retrieval_dto import (
    RetrievalMetricsDTO,
    RetrievalQueryLogDTO,
    RetrievalResultDTO,
    SearchRequestDTO,
    SearchSandboxResponseDTO,
)
from backend.modules.retrieval.services.retrieval_service import RetrievalOrchestrator

logger = get_logger(__name__)
router = APIRouter(prefix="/retrieval", tags=["Hybrid Retrieval Engine"])


def _build_metadata(request: Request) -> ResponseMetadata:
    req_id = getattr(request.state, "correlation_id", str(uuid.uuid4()))
    return ResponseMetadata(request_id=req_id)


def _handle_retrieval_exception(exc: Exception) -> None:
    from backend.core.exceptions.base import RAGuardException
    from backend.modules.retrieval.schemas.errors import RetrievalDomainException

    if isinstance(exc, RAGuardException):
        raise exc
    logger.error("Unhandled internal retrieval exception", error=str(exc), exc_info=True)
    raise RetrievalDomainException(
        code=RetrievalErrorCode.RET_004,
        message="Internal retrieval service error (`RET_004`).",
    ) from exc


@router.post(
    "/search",
    response_model=SuccessResponse[RetrievalResultDTO],
    status_code=status.HTTP_200_OK,
    summary="Execute multi-stage hybrid search query (Dense + Sparse + Rerank)",
)
async def execute_search(
    request_dto: SearchRequestDTO,
    request: Request,
    tenant_id: str = Depends(resolve_tenant),
    correlation_id: str | None = Header(default=None, alias="X-Correlation-ID"),
    orchestrator: RetrievalOrchestrator = Depends(get_retrieval_orchestrator),
    _rate_limit: None = Depends(RateLimit("retrieval_search", limit=60, window=60, domain="retrieval", key_type="composite", degradation_policy="fail_open")),
) -> SuccessResponse[RetrievalResultDTO]:
    """Execute live multi-stage search with RRF fusion and cross-encoder reranking (`ADR-002`)."""
    corr_id = correlation_id or getattr(
        request.state, "correlation_id", str(uuid.uuid4())
    )
    try:
        result = await orchestrator.execute_hybrid_search(
            options=request_dto,
            tenant_id=tenant_id,
            correlation_id=corr_id,
        )
        return SuccessResponse[RetrievalResultDTO](
            data=result,
            metadata=_build_metadata(request),
        )
    except Exception as exc:
        logger.error("Error executing /search endpoint", error=str(exc))
        _handle_retrieval_exception(exc)


@router.post(
    "/sandbox",
    response_model=SuccessResponse[SearchSandboxResponseDTO],
    status_code=status.HTTP_200_OK,
    summary="Execute multi-stage comparative search for developers/sandbox UI",
)
async def execute_sandbox(
    request_dto: SearchRequestDTO,
    request: Request,
    tenant_id: str = Depends(resolve_tenant),
    correlation_id: str | None = Header(default=None, alias="X-Correlation-ID"),
    orchestrator: RetrievalOrchestrator = Depends(get_retrieval_orchestrator),
) -> SuccessResponse[SearchSandboxResponseDTO]:
    """Execute side-by-side search comparing raw dense, sparse, RRF, and reranked candidates (`ADR-005`)."""
    corr_id = correlation_id or getattr(
        request.state, "correlation_id", str(uuid.uuid4())
    )
    try:
        sandbox_res = await orchestrator.execute_sandbox_search(
            options=request_dto,
            tenant_id=tenant_id,
            correlation_id=corr_id,
        )
        return SuccessResponse[SearchSandboxResponseDTO](
            data=sandbox_res,
            metadata=_build_metadata(request),
        )
    except Exception as exc:
        logger.error("Error executing /sandbox endpoint", error=str(exc))
        _handle_retrieval_exception(exc)


@router.get(
    "/metrics",
    response_model=SuccessResponse[RetrievalMetricsDTO],
    status_code=status.HTTP_200_OK,
    summary="Retrieve tenant search KPIs and stage latency breakdowns",
)
async def get_metrics(
    request: Request,
    tenant_id: str = Depends(resolve_tenant),
    repo: RetrievalRepository = Depends(get_retrieval_repository),
) -> SuccessResponse[RetrievalMetricsDTO]:
    """Fetch aggregate KPIs including total queries, P95 latency, and average candidate densities."""
    try:
        metrics = await repo.get_tenant_metrics(tenant_id)
        return SuccessResponse[RetrievalMetricsDTO](
            data=metrics,
            metadata=_build_metadata(request),
        )
    except Exception as exc:
        logger.error("Error retrieving search metrics", error=str(exc))
        _handle_retrieval_exception(exc)


@router.get(
    "/history",
    response_model=SuccessResponse[list[RetrievalQueryLogDTO]],
    status_code=status.HTTP_200_OK,
    summary="Retrieve paginated retrieval query audit logs",
)
async def get_history(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    tenant_id: str = Depends(resolve_tenant),
    repo: RetrievalRepository = Depends(get_retrieval_repository),
) -> SuccessResponse[list[RetrievalQueryLogDTO]]:
    """Fetch paginated search query execution logs for the active tenant namespace."""
    try:
        logs = await repo.get_query_history(
            tenant_id=tenant_id, limit=limit, offset=offset
        )
        dtos = [
            RetrievalQueryLogDTO(
                id=log.id,
                tenant_id=log.tenant_id,
                correlation_id=log.correlation_id,
                query_text=log.query_text,
                dense_candidate_count=log.dense_candidate_count,
                sparse_candidate_count=log.sparse_candidate_count,
                merged_unique_count=log.merged_unique_count,
                final_top_k=log.final_top_k,
                total_duration_ms=log.total_duration_ms,
                stage_breakdown_json=(
                    log.stage_breakdown_json
                    if isinstance(log.stage_breakdown_json, dict)
                    else {}
                ),
            )
            for log in logs
        ]
        return SuccessResponse[list[RetrievalQueryLogDTO]](
            data=dtos,
            metadata=_build_metadata(request),
        )
    except Exception as exc:
        logger.error("Error retrieving query history", error=str(exc))
        _handle_retrieval_exception(exc)


# ── Admin Routes ──────────────────────────────────────────────────────────────

from typing import Any

from backend.modules.retrieval.api.dependencies import get_sparse_index_manager
from backend.core.dependencies.auth import UserContext, require_role
from backend.core.dependencies.database import get_db
from backend.core.dependencies.workspace import require_workspace_admin_or_owner
from backend.core.permissions.rbac import Role
from sqlalchemy.ext.asyncio import AsyncSession


@router.post(
    "/bm25/reindex",
    response_model=SuccessResponse[dict[str, Any]],
    status_code=status.HTTP_200_OK,
    summary="Forcibly clear and rebuild the tenant's BM25 index in the current process",
)
async def admin_reindex_bm25(
    request: Request,
    tenant_id: str = Depends(resolve_tenant),
    current_user: UserContext = Depends(require_role(Role.ADMIN)),
    db: AsyncSession = Depends(get_db),
    index_manager: Any = Depends(get_sparse_index_manager),
) -> SuccessResponse[dict[str, Any]]:
    user_role = Role.from_str(current_user.role) if isinstance(current_user.role, str) else current_user.role
    if user_role != Role.PLATFORM_ADMIN:
        try:
            ws_uuid = uuid.UUID(str(tenant_id))
        except ValueError:
            ws_uuid = None
        if ws_uuid is not None:
            await require_workspace_admin_or_owner(ws_uuid, current_user, db)
    try:
        count = await index_manager.rebuild_index(tenant_id)
        return SuccessResponse[dict[str, Any]](
            data={"tenant_id": tenant_id, "indexed_chunks": count, "message": "Index rebuilt successfully"},
            metadata=_build_metadata(request),
        )
    except Exception as exc:
        logger.error("Error rebuilding BM25 index", error=str(exc))
        _handle_retrieval_exception(exc)

@router.get(
    "/bm25/status",
    response_model=SuccessResponse[dict[str, Any]],
    status_code=status.HTTP_200_OK,
    summary="Get the BM25 index status for the current process",
)
async def admin_bm25_status(
    request: Request,
    tenant_id: str = Depends(resolve_tenant),
    index_manager: Any = Depends(get_sparse_index_manager),
) -> SuccessResponse[dict[str, Any]]:
    try:
        status_data = index_manager.get_status(tenant_id)
        return SuccessResponse[dict[str, Any]](
            data=status_data,
            metadata=_build_metadata(request),
        )
    except Exception as exc:
        logger.error("Error getting BM25 index status", error=str(exc))
        _handle_retrieval_exception(exc)
