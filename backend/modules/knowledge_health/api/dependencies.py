"""API Dependencies for Knowledge Health & Lifecycle (`ADR-005`)."""

from typing import Annotated
import uuid

from fastapi import Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.auth.context import UserContext
from backend.core.dependencies.auth import get_current_user
from backend.core.dependencies.database import get_db as get_db_session
from backend.core.dependencies.workspace import require_workspace_admin_or_owner
from backend.modules.knowledge_health.services.health_service import KnowledgeHealthOrchestrator


async def require_kh_workspace_admin(
    user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> UserContext:
    """Enforce live DB active OWNER/ADMIN membership for Knowledge Health endpoints."""
    if not user.tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Active workspace context required.",
        )
    try:
        ws_id = uuid.UUID(str(user.tenant_id))
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid workspace identifier.",
        ) from exc

    await require_workspace_admin_or_owner(
        workspace_id=ws_id,
        current_user=user,
        session=session,
    )
    return user


AdminAuth = Annotated[UserContext, Depends(require_kh_workspace_admin)]


async def get_health_orchestrator(
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> KnowledgeHealthOrchestrator:
    """Dependency yielding a configured `KnowledgeHealthOrchestrator` domain service."""
    return KnowledgeHealthOrchestrator(session)
