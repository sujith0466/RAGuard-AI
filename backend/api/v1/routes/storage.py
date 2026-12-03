from pathlib import Path

import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.auth.context import UserContext
from backend.core.dependencies.auth import get_optional_user
from backend.core.dependencies.database import get_db
from backend.core.dependencies.workspace import get_workspace_member_or_raise
from backend.core.permissions.rbac import Role

router = APIRouter(prefix="/storage", tags=["storage"])

# This should match LocalStorageProvider's base_path
STORAGE_DIR = Path("data/storage")
ALLOWED_BUCKETS = frozenset({"avatars", "documents"})


@router.get("/{bucket}/{filename:path}")
async def get_file(
    bucket: str,
    filename: str,
    user: UserContext | None = Depends(get_optional_user),
    session: AsyncSession = Depends(get_db),
):
    """Serve files uploaded to local storage."""

    if bucket not in ALLOWED_BUCKETS:
        raise HTTPException(status_code=403, detail="Invalid storage bucket")

    # Authorization checks
    if bucket != "avatars":
        if not user:
            raise HTTPException(status_code=401, detail="Authentication required for this bucket")

        user_role_str = str(getattr(user, "role", "")).upper()
        if user_role_str.startswith("ROLE."):
            user_role_str = user_role_str.split(".", 1)[1]
        if user_role_str in (Role.PLATFORM_SUPPORT.value, Role.PLATFORM_AUDITOR.value):
            raise HTTPException(status_code=403, detail="Platform diagnostic roles are excluded from customer storage access")

        # Tenant isolation across all protected buckets
        parts = filename.replace("\\", "/").split("/")
        if not parts or parts[0] != user.tenant_id:
            raise HTTPException(status_code=403, detail="Cross-tenant access forbidden")

        if user_role_str != Role.PLATFORM_ADMIN.value:
            try:
                ws_uuid = uuid.UUID(str(user.tenant_id))
            except (ValueError, TypeError):
                raise HTTPException(status_code=403, detail="Invalid workspace context")
            await get_workspace_member_or_raise(ws_uuid, user, session)

    file_path = STORAGE_DIR / bucket / filename

    # Security check to prevent directory traversal across storage root, buckets, and tenants
    try:
        storage_root = STORAGE_DIR.resolve()
        bucket_root = (STORAGE_DIR / bucket).resolve()
        if not bucket_root.is_relative_to(storage_root):
            raise HTTPException(status_code=403, detail="Forbidden")
        resolved_file = file_path.resolve()
        if not resolved_file.is_relative_to(bucket_root):
            raise HTTPException(status_code=403, detail="Forbidden")
        if bucket != "avatars":
            tenant_root = (bucket_root / str(user.tenant_id)).resolve()
            if not resolved_file.is_relative_to(tenant_root):
                raise HTTPException(status_code=403, detail="Cross-tenant access forbidden")
    except ValueError:
         raise HTTPException(status_code=403, detail="Forbidden")

    if not resolved_file.exists() or not resolved_file.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    return FileResponse(resolved_file)
