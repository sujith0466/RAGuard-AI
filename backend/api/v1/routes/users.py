from fastapi import APIRouter, Depends, File, Header, HTTPException, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.v1.schemas.users import (
    UserPreferencesUpdate,
    UserProfileUpdate,
    UserResponse,
    UserWorkspaceUpdate,
    UserDeactivateRequest,
    UserDeactivateResponse,
)
from backend.core.auth.context import UserContext
from backend.core.dependencies.auth import get_current_user, is_verified_platform_admin
from backend.core.dependencies.database import get_db
from backend.core.dependencies.rate_limit import RateLimit
from backend.core.dependencies.storage import get_current_storage_provider
from backend.core.dependencies.user import get_user_profile_service
from backend.document.storage.base import StorageProvider
from backend.models.entities.user import User
from backend.services.user.profile_service import (
    ProfileUpdateConflictError,
    UsernameTakenError,
    UserProfileService,
)

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me", response_model=UserResponse)
async def get_my_profile(
    current_user: UserContext = Depends(get_current_user),
    profile_service: UserProfileService = Depends(get_user_profile_service),
):
    """Get the current authenticated user's full profile and settings."""
    user = await profile_service.get_profile(current_user.user_id)
    return user


@router.patch("/me/profile", response_model=UserResponse)
async def update_my_profile(
    update_data: UserProfileUpdate,
    if_match: int | None = Header(None, alias="If-Match", description="Expected current version of the profile for optimistic locking"),
    current_user: UserContext = Depends(get_current_user),
    profile_service: UserProfileService = Depends(get_user_profile_service),
):
    """Update user profile information."""
    try:
        if if_match is None:
            # Backward compatibility: skip optimistic locking check if header not provided
            current = await profile_service.get_profile(current_user.user_id)
            if_match = current.version

        updated_user = await profile_service.update_profile(
            user_id=current_user.user_id,
            update_data=update_data,
            expected_version=if_match,
        )
        return updated_user
    except ProfileUpdateConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except UsernameTakenError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))



@router.patch("/me/preferences", response_model=UserResponse)
async def update_my_preferences(
    update_data: UserPreferencesUpdate,
    current_user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Update user preferences (UI, AI, Notifications)."""
    stmt = select(User).where(User.id == current_user.id)
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    current_prefs = user.preferences or {}
    current_prefs.update(update_data.preferences.model_dump(exclude_unset=True))
    user.preferences = current_prefs

    await db.commit()
    await db.refresh(user)

    user_dict = {
        "id": str(user.id),
        "email": user.email,
        "username": user.username,
        "avatar_url": user.avatar_url,
        "role": user.role,
        "is_active": user.is_active,
        "profile_data": user.profile_data or {},
        "preferences": user.preferences or {},
        "workspace_settings": user.workspace_settings or {},
    }
    return user_dict


@router.patch("/me/workspace", response_model=UserResponse)
async def update_my_workspace(
    update_data: UserWorkspaceUpdate,
    current_user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Update workspace settings."""
    stmt = select(User).where(User.id == current_user.id)
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    current_ws = user.workspace_settings or {}
    current_ws.update(update_data.workspace_settings.model_dump(exclude_unset=True))
    user.workspace_settings = current_ws

    await db.commit()
    await db.refresh(user)

    user_dict = {
        "id": str(user.id),
        "email": user.email,
        "username": user.username,
        "avatar_url": user.avatar_url,
        "role": user.role,
        "is_active": user.is_active,
        "profile_data": user.profile_data or {},
        "preferences": user.preferences or {},
        "workspace_settings": user.workspace_settings or {},
    }
    return user_dict


@router.post("/me/avatar", response_model=UserResponse)
async def upload_avatar(
    file: UploadFile = File(...),
    current_user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    storage: StorageProvider = Depends(get_current_storage_provider),
):
    """Upload user avatar and update profile."""
    stmt = select(User).where(User.id == current_user.id)
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    allowed_types = {
        "image/jpeg": "jpg",
        "image/png": "png",
        "image/gif": "gif",
        "image/webp": "webp",
    }
    if file.content_type not in allowed_types:
        raise HTTPException(status_code=400, detail="Invalid image format")

    max_size = 5 * 1024 * 1024
    content = await file.read(max_size + 1)
    if len(content) > max_size:
        raise HTTPException(status_code=413, detail="File too large (max 5MB)")

    # Validate magic bytes and derive extension server-side (never trust client filename)
    detected_ext: str | None = None
    if content.startswith(b"\xff\xd8\xff"):
        detected_ext = "jpg"
    elif content.startswith(b"\x89PNG\r\n\x1a\n"):
        detected_ext = "png"
    elif content.startswith((b"GIF87a", b"GIF89a")):
        detected_ext = "gif"
    elif len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        detected_ext = "webp"

    if detected_ext is None or detected_ext != allowed_types[file.content_type]:
        raise HTTPException(status_code=400, detail="File content does not match declared image format")

    await file.seek(0)

    # If user already has an avatar, delete it
    if user.avatar_url and "/avatars/" in user.avatar_url:
        try:
            # Extract object key (e.g. avatars/123/img.jpg) from URL
            parts = user.avatar_url.split("/avatars/")
            if len(parts) == 2:
                old_key = "avatars/" + parts[1]
                await storage.delete_object(old_key)
        except Exception:
            pass

    # Upload new file using server-derived extension
    import uuid
    object_key = f"avatars/{current_user.id}/{uuid.uuid4().hex}.{detected_ext}"
    await storage.save_stream(file.file, object_key)

    user.avatar_url = f"/api/v1/storage/{object_key}"

    await db.commit()
    await db.refresh(user)

    user_dict = {
        "id": str(user.id),
        "email": user.email,
        "username": user.username,
        "avatar_url": user.avatar_url,
        "role": user.role,
        "is_active": user.is_active,
        "profile_data": user.profile_data or {},
        "preferences": user.preferences or {},
        "workspace_settings": user.workspace_settings or {},
    }
    return user_dict


@router.post("/me/export")
async def export_my_data(
    current_user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Generates and downloads a clean, server-side data archive of the user's data."""
    from backend.services.user_export import DataExportService
    import uuid

    user_uuid = uuid.UUID(str(current_user.id))
    export_service = DataExportService(db)
    try:
        data = await export_service.generate_user_export(user_uuid)
        return data
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to compile user export data")


@router.post("/me/deactivate", dependencies=[Depends(RateLimit("deactivate-account", 5, 300))])
async def deactivate_my_account(
    request: "UserDeactivateRequest",
    current_user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Deactivates the user's personal account after password re-authentication and sole-owner checks."""
    from backend.services.user_lifecycle import (
        UserLifecycleService,
        ReauthenticationFailedException,
        SoleWorkspaceOwnerConflictException,
        InactiveWorkspaceOwnerConflictException,
        UserDeletionIneligibleException,
        LifecycleException,
    )
    import uuid

    user_uuid = uuid.UUID(str(current_user.id))
    lifecycle_service = UserLifecycleService(db)

    try:
        await lifecycle_service.deactivate_user_account(
            user_id=user_uuid,
            password=request.password,
            confirmation_text=request.confirmation_text,
        )
        return {
            "status": "DEACTIVATED",
            "message": "Your account has been deactivated and all active sessions have been invalidated.",
        }
    except ReauthenticationFailedException as e:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(e))
    except UserDeletionIneligibleException as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": e.code, "reason": e.reason, "details": e.details},
        )
    except (SoleWorkspaceOwnerConflictException, InactiveWorkspaceOwnerConflictException) as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except LifecycleException as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.get("/me/deletion-eligibility")
async def check_my_deletion_eligibility(
    current_user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Check if the current authenticated user is eligible for account deletion or deactivation (WP 7.9)."""
    from backend.services.user_lifecycle import UserLifecycleService
    import uuid

    user_uuid = uuid.UUID(str(current_user.id))
    lifecycle_service = UserLifecycleService(db)
    result = await lifecycle_service.validate_user_deletion_eligibility(user_uuid)
    return {
        "eligible": result.eligible,
        "rejection_code": result.rejection_code,
        "rejection_reason": result.rejection_reason,
        "details": result.details,
    }


@router.get("/{user_id}/deletion-eligibility")
async def check_user_deletion_eligibility(
    user_id: str,
    current_user: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Check if a specific user is eligible for account deletion or deactivation (WP 7.9)."""
    from backend.services.user_lifecycle import UserLifecycleService
    import uuid

    try:
        target_uuid = uuid.UUID(user_id)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid user ID format")

    caller_uuid = uuid.UUID(str(current_user.id))
    if caller_uuid != target_uuid and not await is_verified_platform_admin(db, current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot inspect deletion eligibility of another user",
        )

    lifecycle_service = UserLifecycleService(db)
    result = await lifecycle_service.validate_user_deletion_eligibility(target_uuid)
    return {
        "eligible": result.eligible,
        "rejection_code": result.rejection_code,
        "rejection_reason": result.rejection_reason,
        "details": result.details,
    }
