"""Reliability Module REST API Routes (`ADR-005`, `Phase 2 Milestone 5`).

Exposes endpoints for SLA-guarded reliable search, circuit breaker state monitoring
and admin force-reset, and tenant SLA summaries.
"""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from backend.core.dependencies.auth import UserContext, require_role
from backend.core.dependencies.database import get_db
from backend.core.dependencies.workspace import (
    get_workspace_member_or_raise,
    require_workspace_admin_or_owner,
)
from backend.core.permissions.rbac import Role

from backend.modules.reliability.api.dependencies import (
    get_reliability_gateway,
    get_reliability_repository,
)
from backend.modules.reliability.repositories.reliability_repository import ReliabilityRepository
from backend.modules.reliability.schemas.reliability_dto import (
    CircuitBreakerStateDTO,
    ReliableRetrievalResultDTO,
    SearchOptionsDTO,
    SLASummaryDTO,
)
from backend.modules.reliability.services.reliability_gateway import ReliabilityGateway
from backend.modules.retrieval.api.dependencies import resolve_tenant
from backend.modules.retrieval.schemas.errors import InvalidQueryError

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/reliability", tags=["Retrieval Reliability"])


async def _authorize_reliability_access(
    tenant_id: str,
    current_user: UserContext,
    db: AsyncSession,
    *,
    admin_only: bool = False,
) -> None:
    """Verify active workspace membership (and admin/owner role if ``admin_only``) with fail-closed UUID validation."""
    user_role = Role.from_str(current_user.role) if isinstance(current_user.role, str) else current_user.role
    if user_role != Role.PLATFORM_ADMIN:
        try:
            ws_uuid = UUID(str(tenant_id))
        except (ValueError, TypeError):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Forbidden: Invalid workspace context.",
            )
        if admin_only:
            await require_workspace_admin_or_owner(ws_uuid, current_user, db)
        else:
            await get_workspace_member_or_raise(ws_uuid, current_user, db)


@router.post(
    "/search",
    response_model=ReliableRetrievalResultDTO,
    status_code=status.HTTP_200_OK,
    summary="Execute SLA-guarded reliable search with circuit breaker and fallback failover",
)
async def execute_reliable_search_endpoint(
    options: SearchOptionsDTO,
    tenant_id: str = Depends(resolve_tenant),
    current_user: UserContext = Depends(require_role(Role.MEMBER)),
    gateway: ReliabilityGateway = Depends(get_reliability_gateway),
    db: AsyncSession = Depends(get_db),
) -> ReliableRetrievalResultDTO:
    """Execute hybrid search protected against timeouts and target failures."""
    await _authorize_reliability_access(tenant_id, current_user, db)
    if not options.query or not options.query.strip():
        raise InvalidQueryError("Search query must not be empty (`RET_001`).")

    return await gateway.execute_reliable_search(
        query=options.query.strip(),
        tenant_id=tenant_id,
        options=options,
    )


async def _authorize_circuit_breaker_access(
    target: str,
    tenant_id: str,
    current_user: UserContext,
    gateway: ReliabilityGateway,
    db: AsyncSession,
) -> None:
    user_role = Role.from_str(current_user.role) if isinstance(current_user.role, str) else current_user.role
    if gateway.circuit_breaker.is_system_target(tenant_id, target):
        if user_role != Role.PLATFORM_ADMIN:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Platform administrator privileges required for global system circuit breakers.",
            )
        return

    await _authorize_reliability_access(tenant_id, current_user, db, admin_only=True)


@router.get(
    "/circuit-breakers/{target}",
    response_model=CircuitBreakerStateDTO,
    status_code=status.HTTP_200_OK,
    summary="Fetch current health and error metrics for a target circuit breaker",
)
async def get_circuit_breaker_state_endpoint(
    target: str,
    tenant_id: str = Depends(resolve_tenant),
    current_user: UserContext = Depends(require_role(Role.ADMIN)),
    gateway: ReliabilityGateway = Depends(get_reliability_gateway),
    db: AsyncSession = Depends(get_db),
) -> CircuitBreakerStateDTO:
    """Retrieve circuit state, failure counters, and cooldown TTL."""
    await _authorize_circuit_breaker_access(target, tenant_id, current_user, gateway, db)
    return await gateway.get_circuit_breaker_state(tenant_id=tenant_id, target=target)


@router.post(
    "/circuit-breakers/{target}/reset",
    status_code=status.HTTP_200_OK,
    summary="Administrator operation to force reset a tripped circuit breaker back to CLOSED",
)
async def force_reset_circuit_breaker_endpoint(
    target: str,
    tenant_id: str = Depends(resolve_tenant),
    current_user: UserContext = Depends(require_role(Role.ADMIN)),
    gateway: ReliabilityGateway = Depends(get_reliability_gateway),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Force reset circuit state and clear failure windows."""
    await _authorize_circuit_breaker_access(target, tenant_id, current_user, gateway, db)
    success = await gateway.force_reset_circuit_breaker(
        tenant_id=tenant_id, target=target
    )
    return {"success": success, "target": target, "state": "CLOSED"}


@router.get(
    "/sla-summary",
    response_model=SLASummaryDTO,
    status_code=status.HTTP_200_OK,
    summary="Fetch tenant SLA compliance rates, fallback frequencies, and P95 latency",
)
async def get_sla_summary_endpoint(
    tenant_id: str = Depends(resolve_tenant),
    current_user: UserContext = Depends(require_role(Role.MEMBER)),
    repository: ReliabilityRepository = Depends(get_reliability_repository),
    db: AsyncSession = Depends(get_db),
) -> SLASummaryDTO:
    """Retrieve aggregate SLA metrics across recent tenant search queries."""
    await _authorize_reliability_access(tenant_id, current_user, db)
    return await repository.get_tenant_sla_summary(tenant_id)
