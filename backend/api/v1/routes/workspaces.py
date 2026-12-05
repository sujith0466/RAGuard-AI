import re
from typing import Any
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from backend.api.v1.schemas.workspace import (
    ArchiveWorkspaceRequest,
    CreateWorkspaceRequest,
    HardDeleteWorkspaceRequest,
    RestoreDeletedWorkspaceRequest,
    RestoreWorkspaceRequest,
    SoftDeleteWorkspaceRequest,
    SuspendWorkspaceRequest,
    UnsuspendWorkspaceRequest,
    UpdateWorkspaceRequest,
    WorkspaceDataResponse,
    WorkspaceResponse,
)
from backend.api.v1.schemas.workspace_onboarding import (
    CurrentWorkspaceData,
    CurrentWorkspaceResponse,
    JoinCodeGenerateResponse,
    JoinCodeSettingsPatchRequest,
    JoinCodeSettingsSchema,
    WorkspaceJoinAccessResponse,
    JoiningMode,
    JoinWorkspaceData,
    JoinWorkspaceRequest,
    JoinWorkspaceResponse,
    SwitchWorkspaceData,
    SwitchWorkspaceRequest,
    SwitchWorkspaceResponse,
    TENANT_UUID_PATTERN,
    UserWorkspaceMembership,
    UserWorkspacesListResponse,
    WorkspacePreviewData,
    WorkspacePreviewResponse,
)
from backend.api.v1.schemas.workspace_settings import (
    WorkspaceBrandingDataResponse,
    WorkspaceBrandingDiffResponse,
    WorkspaceBrandingPreviewRequest,
    WorkspaceBrandingPublishRequest,
    WorkspaceBrandingResponse,
    WorkspaceBrandingRollbackRequest,
    WorkspaceSettingsDataResponse,
    WorkspaceSettingsHistoryData,
    WorkspaceSettingsHistoryResponse,
    WorkspaceSettingsImportRequest,
    WorkspaceSettingsPatchRequest,
    WorkspaceSettingsResetRequest,
    WorkspaceSettingsResponse,
)
from backend.core.auth.context import UserContext
from backend.core.dependencies.auth import (
    get_current_user,
    require_platform_admin,
    require_role,
    verify_platform_admin_db,
)
from backend.core.dependencies.rate_limit import RateLimit
from backend.core.dependencies.database import (
    get_db,
    get_join_code_service,
    get_workspace_joining_service,
    get_workspace_management_service,
    get_workspace_member_repository,
    get_workspace_provisioning_service,
    get_workspace_repository,
    get_workspace_settings_service,
    get_workspace_switching_service,
)
from backend.core.permissions.rbac import Role
from backend.models.entities.workspace import WorkspaceStatus
from backend.models.entities.workspace_member import MemberStatus
from backend.repositories.workspace import WorkspaceRepository
from backend.repositories.workspace_member import WorkspaceMemberRepository
from backend.services.workspace.join_code_service import JoinCodeService
from backend.services.workspace.workspace_joining_service import (
    WorkspaceIdentifierInvalidError,
    WorkspaceInvitationJoinError,
    WorkspaceJoinCodeInvalidError,
    WorkspaceJoinForbiddenError,
    WorkspaceJoinIntentMismatchError,
    WorkspaceJoiningService,
    WorkspaceMembershipConflictError,
    WorkspaceTargetNotFoundError,
)
from backend.services.workspace.management_service import (
    WorkspaceConflictError,
    WorkspaceInvalidStateError,
    WorkspaceManagementService,
    WorkspaceNotFoundError,
    WorkspaceUnauthorizedError,
)
from backend.services.workspace.provisioning_service import (
    WorkspaceProvisioningConflictError,
    WorkspaceProvisioningService,
    WorkspaceQuotaExceededError,
)
from backend.services.workspace.settings_service import WorkspaceSettingsService
from backend.services.workspace.workspace_switching_service import (
    WorkspaceSwitchError,
    WorkspaceSwitchForbiddenError,
    WorkspaceSwitchInvalidIdentifierError,
    WorkspaceSwitchNotFoundError,
    WorkspaceSwitchingService,
)

router = APIRouter(prefix="/workspaces", tags=["Workspaces"])
logger = structlog.get_logger(__name__)


async def _resolve_verified_platform_admin(
    session: AsyncSession,
    current_user: UserContext,
) -> bool:
    """Return True only when caller is a non-simulated, DB-verified PLATFORM_ADMIN."""
    try:
        user_role = Role.from_str(str(current_user.role))
    except ValueError:
        return False
    if user_role != Role.PLATFORM_ADMIN or getattr(current_user, "demo_simulated", False):
        return False
    try:
        await verify_platform_admin_db(session, current_user)
        return True
    except Exception:
        return False


@router.post(
    "",
    response_model=WorkspaceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new workspace",
    dependencies=[
        Depends(
            RateLimit(
                action="workspace_create",
                limit=5,
                window=3600,
                domain="api",
                key_type="global_user",
                degradation_policy="fail_closed",
            )
        )
    ],
)
async def create_workspace(
    request: CreateWorkspaceRequest,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    provisioning_service: WorkspaceProvisioningService = Depends(get_workspace_provisioning_service),
) -> WorkspaceResponse:
    """Create a new workspace and provision its required resources."""

    # We require the user to be verified
    if not current_user.is_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email verification required to create a workspace.",
        )

    try:
        from backend.database.rls import apply_rls_context
        await apply_rls_context(session, user_id=str(current_user.id), bypass=True)
        workspace = await provisioning_service.create_workspace(
            session=session,
            name=request.name,
            user_id=current_user.id,
            description=request.description,
        )

        return WorkspaceResponse(
            success=True,
            data=WorkspaceDataResponse(
                id=workspace.id,
                public_id=workspace.public_id,
                name=workspace.name,
                slug=workspace.slug,
                description=workspace.description,
                status=workspace.status,
                provisioning_status=workspace.provisioning_status,
                updated_at=workspace.updated_at,
            ),
        )
    except WorkspaceQuotaExceededError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e)) from e
    except WorkspaceProvisioningConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
    except Exception as e:
        logger.exception("Failed to create workspace")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while creating the workspace.",
        ) from e


@router.get(
    "/lookup",
    response_model=WorkspacePreviewResponse,
    status_code=status.HTTP_200_OK,
    summary="Resolve public workspace preview by Workspace ID or slug",
)
async def lookup_workspace(
    identifier: str = Query(..., min_length=2, max_length=100, description="Public Workspace ID or slug"),
    workspace_repo: WorkspaceRepository = Depends(get_workspace_repository),
) -> WorkspacePreviewResponse:
    """Resolve a workspace public preview by public Workspace ID or slug.

    SECURITY INVARIANTS:
    1. Tenant UUID cannot be passed as an identifier for public lookup.
    2. Response never exposes internal tenant UUID, quotas, secrets, or internal member lists.
    """
    clean_identifier = identifier.strip()

    # Rejection of Tenant UUID (internal ID boundary protection)
    if re.match(TENANT_UUID_PATTERN, clean_identifier):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tenant ID (UUID) cannot be used for public workspace lookup. Use the public Workspace ID or slug.",
        )

    from backend.database.rls import apply_rls_context
    await apply_rls_context(workspace_repo.session, bypass=True)

    # 1. Try public Workspace ID (uppercase)
    workspace = await workspace_repo.get_by_public_id(clean_identifier.upper())

    # 2. If not found, try slug (lowercase)
    if not workspace:
        workspace = await workspace_repo.get_by_slug(clean_identifier.lower())

    if not workspace or workspace.status != WorkspaceStatus.ACTIVE.value:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Workspace not found.",
        )

    open_join = False
    require_approval = False
    repo_session = getattr(workspace_repo, "session", None)
    if isinstance(repo_session, AsyncSession):
        from backend.repositories.workspace_settings import WorkspaceSettingsRepository
        settings_repo = WorkspaceSettingsRepository(repo_session)
        ws_settings = await settings_repo.get_by_workspace_id(workspace.id)
        if ws_settings and isinstance(getattr(ws_settings, "settings_json", None), dict):
            open_join = bool(ws_settings.settings_json.get("open_join", False))
            require_approval = bool(ws_settings.settings_json.get("join_code_require_approval", False))

    return WorkspacePreviewResponse(
        success=True,
        message="Workspace preview retrieved successfully.",
        data=WorkspacePreviewData(
            workspace_id=workspace.public_id,
            workspace_name=workspace.name,
            workspace_slug=workspace.slug,
            joining_mode=JoiningMode.OPEN if open_join else JoiningMode.JOIN_CODE,
            requires_join_code=not open_join,
            open_join=open_join,
            require_approval=require_approval,
            default_join_role="MEMBER",
        ),
    )


@router.post(
    "/join",
    response_model=JoinWorkspaceResponse,
    status_code=status.HTTP_200_OK,
    summary="Join an existing workspace",
)
async def join_workspace(
    payload: JoinWorkspaceRequest,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    joining_service: WorkspaceJoiningService = Depends(get_workspace_joining_service),
) -> JoinWorkspaceResponse:
    """Authoritative workspace joining endpoint for authenticated users.

    Supports:
    - Mode 1: Open Workspace ID (open_join=True)
    - Mode 2: Protected Workspace ID + Join Code (VR-XXXXXX)
    - Mode 3: Invitation Token (sec_inv_*)
    """
    try:
        data = await joining_service.join_workspace(
            session=session,
            user_id=current_user.id,
            user_email=current_user.email,
            workspace_identifier=payload.workspace_id,
            join_code=payload.join_code,
            invitation_token=payload.invitation_token,
        )
        return JoinWorkspaceResponse(
            success=True,
            message="Successfully joined workspace.",
            data=data,
        )
    except WorkspaceIdentifierInvalidError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except WorkspaceTargetNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except WorkspaceMembershipConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except WorkspaceJoinIntentMismatchError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except WorkspaceJoinForbiddenError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except (WorkspaceJoinCodeInvalidError, WorkspaceInvitationJoinError) as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.exception("Unexpected error in join_workspace")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while joining the workspace.",
        )


@router.get(
    "/current",
    response_model=CurrentWorkspaceResponse,
    status_code=status.HTTP_200_OK,
    summary="Get current active workspace session context",
)
async def get_current_workspace(
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    workspace_repo: WorkspaceRepository = Depends(get_workspace_repository),
    member_repo: WorkspaceMemberRepository = Depends(get_workspace_member_repository),
) -> CurrentWorkspaceResponse:
    """Retrieve authoritative current active workspace context for the authenticated caller."""
    if not current_user.tenant_id:
        return CurrentWorkspaceResponse(success=True, data=None)

    try:
        active_ws_uuid = uuid.UUID(str(current_user.tenant_id))
    except (ValueError, TypeError):
        return CurrentWorkspaceResponse(success=True, data=None)

    workspace = await workspace_repo.get_by_id(active_ws_uuid)
    if not workspace or workspace.status != WorkspaceStatus.ACTIVE.value:
        return CurrentWorkspaceResponse(success=True, data=None)

    membership = await member_repo.get_membership(workspace.id, current_user.id, include_suspended=False)
    if not membership:
        return CurrentWorkspaceResponse(success=True, data=None)

    return CurrentWorkspaceResponse(
        success=True,
        data=CurrentWorkspaceData(
            workspace_id=workspace.id,
            public_id=workspace.public_id,
            name=workspace.name,
            slug=workspace.slug,
            role=membership.role,
            status=workspace.status,
            joined_at=membership.joined_at,
            updated_at=workspace.updated_at,
        ),
    )


@router.get(
    "/mine",
    response_model=UserWorkspacesListResponse,
    status_code=status.HTTP_200_OK,
    summary="List all active workspaces for the authenticated caller",
)
async def list_my_workspaces(
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> UserWorkspacesListResponse:
    """Returns all active workspaces the calling user belongs to, with membership role and active context flag."""
    from backend.models.entities.workspace import Workspace, WorkspaceStatus
    from backend.models.entities.workspace_member import MemberStatus, WorkspaceMember
    from sqlalchemy import select

    stmt = (
        select(Workspace, WorkspaceMember.role, WorkspaceMember.status)
        .join(WorkspaceMember, Workspace.id == WorkspaceMember.workspace_id)
        .where(
            WorkspaceMember.user_id == current_user.id,
            WorkspaceMember.status == MemberStatus.ACTIVE.value,
            WorkspaceMember.is_deleted == False,
            Workspace.status == WorkspaceStatus.ACTIVE.value,
            Workspace.is_deleted == False,
        )
        .order_by(Workspace.name.asc())
    )
    result = await session.execute(stmt)
    rows = result.all()

    items = []
    current_tid = str(current_user.tenant_id) if current_user.tenant_id else None

    for ws, role, member_status in rows:
        items.append(
            UserWorkspaceMembership(
                workspace_id=ws.id,
                public_id=ws.public_id,
                name=ws.name,
                slug=ws.slug,
                role=role,
                status=member_status,
                is_active_context=(str(ws.id) == current_tid),
            )
        )

    return UserWorkspacesListResponse(
        success=True,
        total=len(items),
        items=items,
    )


@router.post(
    "/{workspace_id}/switch",
    response_model=SwitchWorkspaceResponse,
    status_code=status.HTTP_200_OK,
    summary="Switch active workspace session context",
)
async def switch_workspace(
    workspace_id: str,
    request: Request,
    response: Response,
    payload: SwitchWorkspaceRequest | None = None,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    switching_service: WorkspaceSwitchingService = Depends(get_workspace_switching_service),
) -> SwitchWorkspaceResponse:
    """Authoritative workspace context switching endpoint.

    Validates membership server-side, derives authoritative role, rotates session/JWT,
    and updates user active context.
    """
    target_identifier = (
        str(payload.workspace_id)
        if (payload and payload.workspace_id is not None)
        else workspace_id
    )

    current_jti = None
    current_exp = None
    token_payload = getattr(request.state, "token_payload", None)
    if token_payload:
        current_jti = token_payload.jti
        current_exp = token_payload.exp

    user_agent = request.headers.get("user-agent")
    ip_address = request.client.host if request.client else None

    try:
        data, raw_refresh = await switching_service.switch_workspace(
            session=session,
            user_id=current_user.id,
            workspace_identifier=target_identifier,
            current_jti=current_jti,
            current_exp=current_exp,
            user_agent=user_agent,
            ip_address=ip_address,
        )

        from backend.core.config import get_settings
        settings = get_settings()
        response.set_cookie(
            key="refresh_token",
            value=raw_refresh,
            max_age=7 * 24 * 60 * 60,
            httponly=True,
            secure=settings.security.cookie_secure,
            samesite="strict",
            path="/api/v1/auth/refresh",
        )

        return SwitchWorkspaceResponse(
            success=True,
            message="Workspace context switched successfully.",
            data=data,
        )
    except WorkspaceSwitchInvalidIdentifierError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except WorkspaceSwitchNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except WorkspaceSwitchForbiddenError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except Exception as e:
        logger.exception("Unexpected error in switch_workspace")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while switching workspace.",
        ) from e


@router.get(
    "/{workspace_id}",
    response_model=WorkspaceResponse,
    status_code=status.HTTP_200_OK,
    summary="Get workspace details",
)
async def get_workspace(
    workspace_id: uuid.UUID,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    management_service: WorkspaceManagementService = Depends(get_workspace_management_service),
) -> WorkspaceResponse:
    """Retrieve workspace details by ID."""
    try:
        member = await management_service.workspace_member_repo.get_membership(
            workspace_id, current_user.id, include_suspended=False
        )
        is_active_member = bool(member and member.status == MemberStatus.ACTIVE.value)
        if not is_active_member:
            if current_user.role == Role.PLATFORM_ADMIN:
                await verify_platform_admin_db(session, current_user)
            else:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Workspace not found or access denied.",
                )

        workspace = await management_service.workspace_repo.get_by_id(workspace_id)
        if not workspace:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Workspace not found.",
            )

        return WorkspaceResponse(
            success=True,
            data=WorkspaceDataResponse(
                id=workspace.id,
                public_id=workspace.public_id,
                name=workspace.name,
                slug=workspace.slug,
                description=workspace.description,
                status=workspace.status,
                provisioning_status=workspace.provisioning_status,
                updated_at=workspace.updated_at,
                suspended_at=workspace.suspended_at,
                deleted_at=workspace.deleted_at,
                purge_at=workspace.purge_at,
                deleted_by_user_id=workspace.deleted_by_user_id,
                deletion_reason_code=workspace.deletion_reason_code,
                deletion_reason_text=workspace.deletion_reason_text,
            ),
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Failed to get workspace")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while fetching the workspace.",
        ) from e


@router.patch(
    "/{workspace_id}",
    response_model=WorkspaceResponse,
    status_code=status.HTTP_200_OK,
    summary="Update workspace details",
)
async def update_workspace(
    workspace_id: uuid.UUID,
    request: UpdateWorkspaceRequest,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    management_service: WorkspaceManagementService = Depends(get_workspace_management_service),
) -> WorkspaceResponse:
    """Update workspace name or description with optimistic locking."""
    if not current_user.is_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email verification required to update a workspace.",
        )

    if request.name is None and request.description is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Empty PATCH request. Must provide name or description to update.",
        )

    try:
        user_role = Role.from_str(str(current_user.role))
        is_platform_admin = await _resolve_verified_platform_admin(session, current_user)
        workspace = await management_service.update_workspace(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            expected_updated_at=request.expected_updated_at,
            name=request.name,
            description=request.description,
            is_platform_admin=is_platform_admin,
        )

        return WorkspaceResponse(
            success=True,
            data=WorkspaceDataResponse(
                id=workspace.id,
                public_id=workspace.public_id,
                name=workspace.name,
                slug=workspace.slug,
                description=workspace.description,
                status=workspace.status,
                provisioning_status=workspace.provisioning_status,
                updated_at=workspace.updated_at,
                suspended_at=workspace.suspended_at,
                deleted_at=workspace.deleted_at,
                purge_at=workspace.purge_at,
                deleted_by_user_id=workspace.deleted_by_user_id,
                deletion_reason_code=workspace.deletion_reason_code,
                deletion_reason_text=workspace.deletion_reason_text,
            )
        )
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except WorkspaceUnauthorizedError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except WorkspaceInvalidStateError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except WorkspaceConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except Exception as e:
        logger.exception("Failed to update workspace")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while updating the workspace."
        ) from e


@router.post(
    "/{workspace_id}/archive",
    response_model=WorkspaceResponse,
    status_code=status.HTTP_200_OK,
    summary="Archive workspace",
)
async def archive_workspace(
    workspace_id: uuid.UUID,
    request: ArchiveWorkspaceRequest,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    management_service: WorkspaceManagementService = Depends(get_workspace_management_service),
) -> WorkspaceResponse:
    """Archive a workspace."""
    if not current_user.is_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email verification required to archive a workspace.",
        )

    try:
        workspace = await management_service.archive_workspace(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            expected_updated_at=request.expected_updated_at,
            confirmation_name=request.confirmation_name,
            reason=request.reason
        )

        return WorkspaceResponse(
            success=True,
            data=WorkspaceDataResponse(
                id=workspace.id,
                name=workspace.name,
                slug=workspace.slug,
                description=workspace.description,
                status=workspace.status,
                provisioning_status=workspace.provisioning_status,
                updated_at=workspace.updated_at,
                suspended_at=workspace.suspended_at,
            )
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except WorkspaceUnauthorizedError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except WorkspaceInvalidStateError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except WorkspaceConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except Exception as e:
        logger.exception("Failed to archive workspace")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while archiving the workspace."
        ) from e


@router.post(
    "/{workspace_id}/restore",
    response_model=WorkspaceResponse,
    status_code=status.HTTP_200_OK,
    summary="Restore workspace",
)
async def restore_workspace(
    workspace_id: uuid.UUID,
    request: RestoreWorkspaceRequest,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    management_service: WorkspaceManagementService = Depends(get_workspace_management_service),
) -> WorkspaceResponse:
    """Restore an archived workspace."""
    if not current_user.is_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email verification required to restore a workspace.",
        )

    try:
        workspace = await management_service.restore_workspace(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            expected_updated_at=request.expected_updated_at
        )

        return WorkspaceResponse(
            success=True,
            data=WorkspaceDataResponse(
                id=workspace.id,
                name=workspace.name,
                slug=workspace.slug,
                description=workspace.description,
                status=workspace.status,
                provisioning_status=workspace.provisioning_status,
                updated_at=workspace.updated_at,
                suspended_at=workspace.suspended_at,
            )
        )
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except WorkspaceUnauthorizedError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except WorkspaceInvalidStateError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except WorkspaceConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except Exception as e:
        logger.exception("Failed to restore workspace")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while restoring the workspace."
        ) from e


@router.post(
    "/{workspace_id}/suspend",
    response_model=WorkspaceResponse,
    status_code=status.HTTP_200_OK,
    summary="Suspend workspace (Platform Admin only)",
)
async def suspend_workspace(
    workspace_id: uuid.UUID,
    request: SuspendWorkspaceRequest,
    current_user: UserContext = Depends(require_platform_admin()),
    session: AsyncSession = Depends(get_db),
    management_service: WorkspaceManagementService = Depends(get_workspace_management_service),
) -> WorkspaceResponse:
    """Suspend a workspace by Platform Admin."""
    try:
        workspace = await management_service.suspend_workspace(
            session=session,
            workspace_id=workspace_id,
            admin_id=current_user.id,
            admin_email=current_user.email,
            expected_updated_at=request.expected_updated_at,
            confirmation_name=request.confirmation_name,
            reason_code=request.reason_code.value,
            reason_text=request.reason_text,
            is_platform_admin=True,
        )

        return WorkspaceResponse(
            success=True,
            data=WorkspaceDataResponse(
                id=workspace.id,
                name=workspace.name,
                slug=workspace.slug,
                description=workspace.description,
                status=workspace.status,
                provisioning_status=workspace.provisioning_status,
                updated_at=workspace.updated_at,
                suspended_at=workspace.suspended_at,
            )
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except WorkspaceUnauthorizedError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except WorkspaceInvalidStateError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except WorkspaceConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except Exception as e:
        logger.exception("Failed to suspend workspace")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while suspending the workspace."
        ) from e


@router.post(
    "/{workspace_id}/unsuspend",
    response_model=WorkspaceResponse,
    status_code=status.HTTP_200_OK,
    summary="Unsuspend workspace (Platform Admin only)",
)
async def unsuspend_workspace(
    workspace_id: uuid.UUID,
    request: UnsuspendWorkspaceRequest,
    current_user: UserContext = Depends(require_platform_admin()),
    session: AsyncSession = Depends(get_db),
    management_service: WorkspaceManagementService = Depends(get_workspace_management_service),
) -> WorkspaceResponse:
    """Unsuspend a workspace by Platform Admin."""
    try:
        workspace = await management_service.unsuspend_workspace(
            session=session,
            workspace_id=workspace_id,
            admin_id=current_user.id,
            admin_email=current_user.email,
            expected_updated_at=request.expected_updated_at,
            reason_text=request.reason_text,
            is_platform_admin=True,
        )

        return WorkspaceResponse(
            success=True,
            data=WorkspaceDataResponse(
                id=workspace.id,
                name=workspace.name,
                slug=workspace.slug,
                description=workspace.description,
                status=workspace.status,
                provisioning_status=workspace.provisioning_status,
                updated_at=workspace.updated_at,
                suspended_at=workspace.suspended_at,
            )
        )
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except WorkspaceUnauthorizedError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except WorkspaceInvalidStateError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except WorkspaceConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except Exception as e:
        logger.exception("Failed to unsuspend workspace")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while unsuspending the workspace."
        ) from e


# ── F3.5 Workspace Soft / Restore / Hard Delete ───────────────────────────────

@router.post(
    "/{workspace_id}/soft-delete",
    response_model=WorkspaceResponse,
    status_code=status.HTTP_200_OK,
    summary="Soft delete workspace (Owner or Platform Admin)",
)
async def soft_delete_workspace(
    workspace_id: uuid.UUID,
    request: SoftDeleteWorkspaceRequest,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    management_service: WorkspaceManagementService = Depends(get_workspace_management_service),
) -> WorkspaceResponse:
    """Soft delete workspace with 30-day retention grace period."""
    try:
        is_platform_admin = await _resolve_verified_platform_admin(session, current_user)
        workspace = await management_service.soft_delete_workspace(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            expected_updated_at=request.expected_updated_at,
            confirmation_name=request.confirmation_name,
            reason_code=request.reason_code.value,
            reason_text=request.reason_text,
            is_platform_admin=is_platform_admin,
        )

        return WorkspaceResponse(
            success=True,
            data=WorkspaceDataResponse(
                id=workspace.id,
                name=workspace.name,
                slug=workspace.slug,
                description=workspace.description,
                status=workspace.status,
                provisioning_status=workspace.provisioning_status,
                updated_at=workspace.updated_at,
                suspended_at=workspace.suspended_at,
                deleted_at=workspace.deleted_at,
                purge_at=workspace.purge_at,
                deleted_by_user_id=workspace.deleted_by_user_id,
                deletion_reason_code=workspace.deletion_reason_code,
                deletion_reason_text=workspace.deletion_reason_text,
            ),
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except WorkspaceUnauthorizedError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except WorkspaceInvalidStateError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except WorkspaceConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except Exception as e:
        logger.exception("Failed to soft delete workspace")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while soft deleting the workspace.",
        ) from e


@router.post(
    "/{workspace_id}/restore-deleted",
    response_model=WorkspaceResponse,
    status_code=status.HTTP_200_OK,
    summary="Restore soft-deleted workspace (Owner or Platform Admin)",
)
async def restore_deleted_workspace(
    workspace_id: uuid.UUID,
    request: RestoreDeletedWorkspaceRequest,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    management_service: WorkspaceManagementService = Depends(get_workspace_management_service),
) -> WorkspaceResponse:
    """Restore a soft-deleted workspace to ACTIVE state within the 30-day grace window."""
    try:
        is_platform_admin = await _resolve_verified_platform_admin(session, current_user)
        workspace = await management_service.restore_deleted_workspace(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            expected_updated_at=request.expected_updated_at,
            is_platform_admin=is_platform_admin,
        )

        return WorkspaceResponse(
            success=True,
            data=WorkspaceDataResponse(
                id=workspace.id,
                name=workspace.name,
                slug=workspace.slug,
                description=workspace.description,
                status=workspace.status,
                provisioning_status=workspace.provisioning_status,
                updated_at=workspace.updated_at,
                suspended_at=workspace.suspended_at,
                deleted_at=workspace.deleted_at,
                purge_at=workspace.purge_at,
                deleted_by_user_id=workspace.deleted_by_user_id,
                deletion_reason_code=workspace.deletion_reason_code,
                deletion_reason_text=workspace.deletion_reason_text,
            ),
        )
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except WorkspaceUnauthorizedError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except WorkspaceInvalidStateError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except WorkspaceConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except Exception as e:
        logger.exception("Failed to restore deleted workspace")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while restoring the deleted workspace.",
        ) from e


@router.post(
    "/{workspace_id}/hard-delete",
    status_code=status.HTTP_200_OK,
    summary="Hard delete workspace immediately (Platform Admin only)",
)
async def hard_delete_workspace(
    workspace_id: uuid.UUID,
    request: HardDeleteWorkspaceRequest,
    current_user: UserContext = Depends(require_platform_admin()),
    session: AsyncSession = Depends(get_db),
    management_service: WorkspaceManagementService = Depends(get_workspace_management_service),
) -> dict[str, Any]:
    """Permanently purge a workspace and all its vector/storage resources."""
    try:
        cleanup_metrics = await management_service.hard_delete_workspace(
            session=session,
            workspace_id=workspace_id,
            admin_id=current_user.id,
            confirmation_slug=request.confirmation_slug,
            reason=request.reason,
            force_immediate=request.force_immediate,
        )
        return {"success": True, "data": cleanup_metrics}
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except WorkspaceUnauthorizedError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except WorkspaceInvalidStateError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.exception("Failed to hard delete workspace")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while hard deleting the workspace.",
        ) from e


# ── F3.6 Workspace Settings ───────────────────────────────────────────────────

@router.get(
    "/{workspace_id}/settings",
    response_model=WorkspaceSettingsResponse,
    status_code=status.HTTP_200_OK,
    summary="Get workspace settings",
)
async def get_workspace_settings(
    workspace_id: uuid.UUID,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    settings_service: WorkspaceSettingsService = Depends(get_workspace_settings_service),
) -> WorkspaceSettingsResponse:
    """Retrieve full validated workspace settings document."""
    try:
        user_role = Role.from_str(str(current_user.role))
        is_platform_admin = await _resolve_verified_platform_admin(session, current_user)
        settings = await settings_service.get_settings(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            is_platform_admin=is_platform_admin,
        )
        return WorkspaceSettingsResponse(
            success=True,
            data=WorkspaceSettingsDataResponse(
                workspace_id=settings.workspace_id,
                settings=settings.settings_json,
                schema_version=settings.schema_version,
                version=settings.version,
                settings_hash=settings.settings_hash,
                updated_at=settings.updated_at,
            ),
        )
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception as e:
        logger.exception("Failed to get workspace settings")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while fetching workspace settings.",
        ) from e


@router.patch(
    "/{workspace_id}/settings",
    response_model=WorkspaceSettingsResponse,
    status_code=status.HTTP_200_OK,
    summary="Patch workspace settings (Owner/Admin)",
)
async def patch_workspace_settings(
    workspace_id: uuid.UUID,
    request: WorkspaceSettingsPatchRequest,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    settings_service: WorkspaceSettingsService = Depends(get_workspace_settings_service),
) -> WorkspaceSettingsResponse:
    user_role = Role.from_str(str(current_user.role))
    if current_user.demo_simulated and user_role not in (Role.ADMIN, Role.OWNER):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only workspace OWNER or ADMIN can modify settings.",
        )
    try:
        is_platform_admin = await _resolve_verified_platform_admin(session, current_user)
        settings = await settings_service.patch_settings(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            expected_updated_at=request.expected_updated_at,
            patch_data=request.settings,
            is_platform_admin=is_platform_admin,
        )
        return WorkspaceSettingsResponse(
            success=True,
            data=WorkspaceSettingsDataResponse(
                workspace_id=settings.workspace_id,
                settings=settings.settings_json,
                schema_version=settings.schema_version,
                version=settings.version,
                settings_hash=settings.settings_hash,
                updated_at=settings.updated_at,
            ),
        )
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e))
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except WorkspaceUnauthorizedError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except WorkspaceConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except Exception as e:
        logger.exception("Failed to patch workspace settings")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while updating workspace settings.",
        ) from e


@router.post(
    "/{workspace_id}/settings/reset",
    response_model=WorkspaceSettingsResponse,
    status_code=status.HTTP_200_OK,
    summary="Reset workspace settings to defaults (Owner/Admin)",
)
async def reset_workspace_settings(
    workspace_id: uuid.UUID,
    request: WorkspaceSettingsResetRequest,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    settings_service: WorkspaceSettingsService = Depends(get_workspace_settings_service),
) -> WorkspaceSettingsResponse:
    user_role = Role.from_str(str(current_user.role))
    if current_user.demo_simulated and user_role not in (Role.ADMIN, Role.OWNER):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only workspace OWNER or ADMIN can modify settings.",
        )
    try:
        is_platform_admin = await _resolve_verified_platform_admin(session, current_user)
        settings = await settings_service.reset_settings(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            expected_updated_at=request.expected_updated_at,
            category=request.category,
            is_platform_admin=is_platform_admin,
        )
        return WorkspaceSettingsResponse(
            success=True,
            data=WorkspaceSettingsDataResponse(
                workspace_id=settings.workspace_id,
                settings=settings.settings_json,
                schema_version=settings.schema_version,
                version=settings.version,
                settings_hash=settings.settings_hash,
                updated_at=settings.updated_at,
            ),
        )
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except WorkspaceUnauthorizedError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except WorkspaceConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except Exception as e:
        logger.exception("Failed to reset workspace settings")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while resetting workspace settings.",
        ) from e


@router.get(
    "/{workspace_id}/settings/export",
    response_model=WorkspaceSettingsResponse,
    status_code=status.HTTP_200_OK,
    summary="Export workspace settings (Owner/Admin)",
)
async def export_workspace_settings(
    workspace_id: uuid.UUID,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    settings_service: WorkspaceSettingsService = Depends(get_workspace_settings_service),
) -> WorkspaceSettingsResponse:
    """Export complete workspace configuration with metadata."""
    try:
        user_role = Role.from_str(str(current_user.role))
        is_platform_admin = await _resolve_verified_platform_admin(session, current_user)
        settings = await settings_service.get_settings(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            is_platform_admin=is_platform_admin,
        )
        return WorkspaceSettingsResponse(
            success=True,
            data=WorkspaceSettingsDataResponse(
                workspace_id=settings.workspace_id,
                settings=settings.settings_json,
                schema_version=settings.schema_version,
                version=settings.version,
                settings_hash=settings.settings_hash,
                updated_at=settings.updated_at,
            ),
        )
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception as e:
        logger.exception("Failed to export workspace settings")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while exporting workspace settings.",
        ) from e


@router.post(
    "/{workspace_id}/settings/import",
    status_code=status.HTTP_200_OK,
    summary="Import workspace settings with optional dry_run (Owner/Admin)",
)
async def import_workspace_settings(
    workspace_id: uuid.UUID,
    request: WorkspaceSettingsImportRequest,
    dry_run: bool = Query(False, description="If true, validate without persisting changes"),
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    settings_service: WorkspaceSettingsService = Depends(get_workspace_settings_service),
) -> dict[str, Any]:
    user_role = Role.from_str(str(current_user.role))
    if current_user.demo_simulated and user_role not in (Role.ADMIN, Role.OWNER):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only workspace OWNER or ADMIN can import settings.",
        )
    try:
        is_platform_admin = await _resolve_verified_platform_admin(session, current_user)
        result = await settings_service.import_settings(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            expected_updated_at=request.expected_updated_at,
            import_payload=request.settings,
            dry_run=dry_run,
            is_platform_admin=is_platform_admin,
        )
        return {"success": True, "data": result}
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e))
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except WorkspaceUnauthorizedError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except WorkspaceConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except Exception as e:
        logger.exception("Failed to import workspace settings")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while importing workspace settings.",
        ) from e


@router.get(
    "/{workspace_id}/settings/history",
    response_model=WorkspaceSettingsHistoryResponse,
    status_code=status.HTTP_200_OK,
    summary="Get settings change history snapshots",
)
async def get_workspace_settings_history(
    workspace_id: uuid.UUID,
    limit: int = Query(50, ge=1, le=100),
    current_user: UserContext = Depends(get_current_user),
    settings_service: WorkspaceSettingsService = Depends(get_workspace_settings_service),
) -> WorkspaceSettingsHistoryResponse:
    """Retrieve version history snapshots for workspace settings."""
    try:
        user_role = Role.from_str(str(current_user.role))
        is_platform_admin = await _resolve_verified_platform_admin(session, current_user)
        history = await settings_service.get_history(
            workspace_id=workspace_id,
            user_id=current_user.id,
            limit=limit,
            is_platform_admin=is_platform_admin,
        )
        return WorkspaceSettingsHistoryResponse(
            success=True,
            data=[
                WorkspaceSettingsHistoryData(
                    id=h.id,
                    workspace_id=h.workspace_id,
                    settings=h.settings_json,
                    schema_version=h.schema_version,
                    version=h.version,
                    settings_hash=h.settings_hash,
                    changed_by_user_id=h.changed_by_user_id,
                    change_reason=h.change_reason,
                    created_at=h.created_at,
                )
                for h in history
            ],
        )
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception as e:
        logger.exception("Failed to fetch settings history")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while fetching settings history.",
        ) from e


# ── F3.7 Workspace Branding Endpoints ────────────────────────────────────────

@router.get(
    "/{workspace_id}/branding",
    response_model=WorkspaceBrandingResponse,
    status_code=status.HTTP_200_OK,
    summary="Get resolved workspace branding and CSS variables",
)
async def get_workspace_branding(
    workspace_id: uuid.UUID,
    preview: bool = Query(False, description="Whether to include staged draft preview branding"),
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    settings_service: WorkspaceSettingsService = Depends(get_workspace_settings_service),
) -> WorkspaceBrandingResponse:
    """Fetch resolved branding configuration with compiled CSS variables and Tailwind tokens."""
    try:
        user_role = Role.from_str(str(current_user.role))
        is_platform_admin = await _resolve_verified_platform_admin(session, current_user)
        branding_data = await settings_service.get_resolved_branding(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            is_preview=preview,
            is_platform_admin=is_platform_admin,
        )
        return WorkspaceBrandingResponse(
            success=True,
            data=WorkspaceBrandingDataResponse(**branding_data),
        )
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception as e:
        logger.exception("Failed to fetch workspace branding")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while fetching workspace branding.",
        ) from e


@router.post(
    "/{workspace_id}/branding/preview",
    response_model=WorkspaceBrandingResponse,
    status_code=status.HTTP_200_OK,
    summary="Stage draft branding preview in Redis",
)
async def stage_branding_preview(
    workspace_id: uuid.UUID,
    request: WorkspaceBrandingPreviewRequest,
    current_user: UserContext = Depends(get_current_user),
    settings_service: WorkspaceSettingsService = Depends(get_workspace_settings_service),
) -> WorkspaceBrandingResponse:
    """Stage draft branding configuration in Redis without affecting production."""
    try:
        user_role = Role.from_str(str(current_user.role))
        is_platform_admin = await _resolve_verified_platform_admin(session, current_user)
        preview_data = await settings_service.stage_branding_preview(
            workspace_id=workspace_id,
            user_id=current_user.id,
            branding_dict=request.branding.model_dump(mode="json"),
            is_platform_admin=is_platform_admin,
        )
        return WorkspaceBrandingResponse(
            success=True,
            data=WorkspaceBrandingDataResponse(**preview_data),
        )
    except WorkspaceUnauthorizedError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e))
    except Exception as e:
        logger.exception("Failed to stage branding preview")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while staging branding preview.",
        ) from e


@router.post(
    "/{workspace_id}/branding/publish",
    response_model=WorkspaceBrandingResponse,
    status_code=status.HTTP_200_OK,
    summary="Publish branding configuration to production",
)
async def publish_branding(
    workspace_id: uuid.UUID,
    request: WorkspaceBrandingPublishRequest,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    settings_service: WorkspaceSettingsService = Depends(get_workspace_settings_service),
) -> WorkspaceBrandingResponse:
    """Publish and commit branding configuration, invalidating CDN/browser cache."""
    try:
        user_role = Role.from_str(str(current_user.role))
        is_platform_admin = await _resolve_verified_platform_admin(session, current_user)
        await settings_service.publish_branding(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            expected_updated_at=request.expected_updated_at,
            branding_dict=request.branding.model_dump(mode="json"),
            change_reason=request.change_reason,
            is_platform_admin=is_platform_admin,
        )
        resolved = await settings_service.get_resolved_branding(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            is_preview=False,
            is_platform_admin=is_platform_admin,
        )
        return WorkspaceBrandingResponse(
            success=True,
            data=WorkspaceBrandingDataResponse(**resolved),
        )
    except WorkspaceUnauthorizedError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except WorkspaceConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e))
    except Exception as e:
        logger.exception("Failed to publish branding")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while publishing branding.",
        ) from e


@router.post(
    "/{workspace_id}/branding/rollback",
    response_model=WorkspaceBrandingResponse,
    status_code=status.HTTP_200_OK,
    summary="Rollback branding to a historical version",
)
async def rollback_branding(
    workspace_id: uuid.UUID,
    request: WorkspaceBrandingRollbackRequest,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    settings_service: WorkspaceSettingsService = Depends(get_workspace_settings_service),
) -> WorkspaceBrandingResponse:
    """Rollback workspace branding to a specific historical snapshot."""
    try:
        user_role = Role.from_str(str(current_user.role))
        is_platform_admin = await _resolve_verified_platform_admin(session, current_user)
        await settings_service.rollback_branding(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            expected_updated_at=request.expected_updated_at,
            target_version=request.target_version,
            change_reason=request.change_reason,
            is_platform_admin=is_platform_admin,
        )
        resolved = await settings_service.get_resolved_branding(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            is_preview=False,
            is_platform_admin=is_platform_admin,
        )
        return WorkspaceBrandingResponse(
            success=True,
            data=WorkspaceBrandingDataResponse(**resolved),
        )
    except WorkspaceUnauthorizedError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except WorkspaceConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.exception("Failed to rollback branding")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while rolling back branding.",
        ) from e


@router.get(
    "/{workspace_id}/branding/diff",
    response_model=WorkspaceBrandingDiffResponse,
    status_code=status.HTTP_200_OK,
    summary="View diff between two historical branding versions",
)
async def diff_workspace_branding(
    workspace_id: uuid.UUID,
    from_version: int = Query(..., ge=1, description="Source historical version"),
    to_version: int = Query(..., ge=1, description="Target historical version"),
    current_user: UserContext = Depends(get_current_user),
    settings_service: WorkspaceSettingsService = Depends(get_workspace_settings_service),
) -> WorkspaceBrandingDiffResponse:
    """Compare branding properties across two historical snapshots."""
    try:
        user_role = Role.from_str(str(current_user.role))
        is_platform_admin = await _resolve_verified_platform_admin(session, current_user)
        diff_data = await settings_service.diff_branding(
            workspace_id=workspace_id,
            user_id=current_user.id,
            from_version=from_version,
            to_version=to_version,
            is_platform_admin=is_platform_admin,
        )
        return WorkspaceBrandingDiffResponse(
            success=True,
            **diff_data,
        )
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.exception("Failed to diff branding versions")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while computing branding diff.",
        ) from e


# ── F3.8 Workspace Join Code Administration (WS-A3) ──────────────────────────

@router.get(
    "/{workspace_id}/join-code",
    response_model=JoinCodeSettingsSchema,
    status_code=status.HTTP_200_OK,
    summary="Get workspace join code settings (Owner/Admin)",
)
async def get_join_code_settings(
    workspace_id: uuid.UUID,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    join_code_service: JoinCodeService = Depends(get_join_code_service),
) -> JoinCodeSettingsSchema:
    """Retrieve safe Join Code settings. Plaintext and hash are NEVER returned."""
    if not current_user.is_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email verification required to access join code settings.",
        )
    user_role = Role.from_str(str(current_user.role))
    if current_user.demo_simulated and user_role not in (Role.ADMIN, Role.OWNER):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only workspace OWNER or ADMIN can manage join code settings.",
        )
    try:
        is_platform_admin = await _resolve_verified_platform_admin(session, current_user)
        return await join_code_service.get_join_code_settings(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            is_platform_admin=is_platform_admin,
        )
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except WorkspaceUnauthorizedError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except Exception as e:
        logger.exception("Failed to get join code settings")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while fetching join code settings.",
        ) from e


@router.get(
    "/{workspace_id}/join-code/access",
    response_model=WorkspaceJoinAccessResponse,
    status_code=status.HTTP_200_OK,
    summary="Get workspace join code access for authenticated members (Owner/Admin/Member)",
)
async def get_join_code_access(
    workspace_id: uuid.UUID,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    join_code_service: JoinCodeService = Depends(get_join_code_service),
) -> WorkspaceJoinAccessResponse:
    """Retrieve active Join Code and link for workspace members (view/copy only, WS-D)."""
    if not current_user.is_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email verification required to access join code credentials.",
        )
    try:
        user_role = Role.from_str(str(current_user.role))
        is_platform_admin = await _resolve_verified_platform_admin(session, current_user)
        return await join_code_service.get_join_access(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            is_platform_admin=is_platform_admin,
        )
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except WorkspaceUnauthorizedError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except Exception as e:
        logger.exception("Failed to get join code access")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while fetching join code access.",
        ) from e


@router.patch(
    "/{workspace_id}/join-code/settings",
    response_model=JoinCodeSettingsSchema,
    status_code=status.HTTP_200_OK,
    summary="Update workspace join code settings (Owner/Admin)",
)
async def patch_join_code_settings(
    workspace_id: uuid.UUID,
    request: JoinCodeSettingsPatchRequest,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    join_code_service: JoinCodeService = Depends(get_join_code_service),
) -> JoinCodeSettingsSchema:
    """Update Join Code settings (enable/disable, default role, approval, max uses)."""
    if not current_user.is_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email verification required to update join code settings.",
        )
    user_role = Role.from_str(str(current_user.role))
    if current_user.demo_simulated and user_role not in (Role.ADMIN, Role.OWNER):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only workspace OWNER or ADMIN can manage join code settings.",
        )
    try:
        is_platform_admin = await _resolve_verified_platform_admin(session, current_user)
        return await join_code_service.patch_join_code_settings(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            request=request,
            is_platform_admin=is_platform_admin,
        )
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except WorkspaceUnauthorizedError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.exception("Failed to update join code settings")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while updating join code settings.",
        ) from e


@router.post(
    "/{workspace_id}/join-code/generate",
    response_model=JoinCodeGenerateResponse,
    status_code=status.HTTP_200_OK,
    summary="Generate workspace join code (Owner/Admin)",
)
async def generate_join_code(
    workspace_id: uuid.UUID,
    expires_in_days: int = Query(30, ge=0, le=365, description="Expiration in days (0 for no expiration)"),
    default_role: str = Query("MEMBER", description="Default role ('MEMBER')"),
    require_approval: bool = Query(False, description="Require admin approval for entrants"),
    max_uses: int | None = Query(None, ge=1, le=10000, description="Optional maximum allowable uses"),
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    join_code_service: JoinCodeService = Depends(get_join_code_service),
) -> JoinCodeGenerateResponse:
    """Generate a new Join Code. Plaintext is returned strictly ONCE in this response."""
    if not current_user.is_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email verification required to generate join code.",
        )
    user_role = Role.from_str(str(current_user.role))
    if current_user.demo_simulated and user_role not in (Role.ADMIN, Role.OWNER):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only workspace OWNER or ADMIN can manage join code settings.",
        )
    try:
        is_platform_admin = await _resolve_verified_platform_admin(session, current_user)
        return await join_code_service.generate_new_join_code(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            is_platform_admin=is_platform_admin,
            expires_in_days=expires_in_days,
            default_role=default_role,
            require_approval=require_approval,
            max_uses=max_uses,
            is_regeneration=False,
        )
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except WorkspaceUnauthorizedError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.exception("Failed to generate join code")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while generating join code.",
        ) from e


@router.post(
    "/{workspace_id}/join-code/regenerate",
    response_model=JoinCodeGenerateResponse,
    status_code=status.HTTP_200_OK,
    summary="Regenerate workspace join code (Owner/Admin)",
)
async def regenerate_join_code(
    workspace_id: uuid.UUID,
    expires_in_days: int = Query(30, ge=0, le=365, description="Expiration in days (0 for no expiration)"),
    max_uses: int | None = Query(None, ge=1, le=10000, description="Optional maximum allowable uses"),
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    join_code_service: JoinCodeService = Depends(get_join_code_service),
) -> JoinCodeGenerateResponse:
    """Regenerate Join Code, immediately invalidating any prior code. Plaintext revealed ONCE."""
    if not current_user.is_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email verification required to regenerate join code.",
        )
    user_role = Role.from_str(str(current_user.role))
    if current_user.demo_simulated and user_role not in (Role.ADMIN, Role.OWNER):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only workspace OWNER or ADMIN can manage join code settings.",
        )
    try:
        is_platform_admin = await _resolve_verified_platform_admin(session, current_user)
        return await join_code_service.generate_new_join_code(
            session=session,
            workspace_id=workspace_id,
            user_id=current_user.id,
            is_platform_admin=is_platform_admin,
            expires_in_days=expires_in_days,
            max_uses=max_uses,
            is_regeneration=True,
        )
    except WorkspaceNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except WorkspaceUnauthorizedError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        logger.exception("Failed to regenerate join code")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An error occurred while regenerating join code.",
        ) from e
