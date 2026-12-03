import uuid

from fastapi import Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.ai.api.dependencies import get_streaming_ai_wrapper_service
from backend.ai.wrapper.service import AIWrapperService
from backend.core.auth.context import UserContext
from backend.core.dependencies.auth import require_workspace
from backend.core.dependencies.database import get_db
from backend.core.dependencies.workspace import get_workspace_member_or_raise
from backend.modules.chat.repositories.chat_repository import ChatRepository
from backend.modules.chat.services.chat_orchestrator import ChatOrchestrator


async def get_chat_repository(session: AsyncSession = Depends(get_db)) -> ChatRepository:
    return ChatRepository(session)


async def require_active_workspace_member(
    user: UserContext = Depends(require_workspace()),
    session: AsyncSession = Depends(get_db),
) -> UserContext:
    """Verify the user has an active WorkspaceMember record in PostgreSQL for their active tenant."""
    try:
        ws_uuid = uuid.UUID(str(user.tenant_id))
    except (ValueError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid active workspace identifier.",
        )
    await get_workspace_member_or_raise(ws_uuid, user, session)
    return user


async def get_chat_orchestrator(
    ai_wrapper_service: AIWrapperService = Depends(get_streaming_ai_wrapper_service),
) -> ChatOrchestrator:
    return ChatOrchestrator(
        ai_wrapper_service=ai_wrapper_service,
    )
