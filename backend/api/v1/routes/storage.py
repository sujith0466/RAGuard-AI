from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from backend.core.auth.context import UserContext
from backend.core.dependencies.auth import get_optional_user

router = APIRouter(prefix="/storage", tags=["storage"])

# This should match LocalStorageProvider's base_path
STORAGE_DIR = Path("data/storage")
ALLOWED_BUCKETS = frozenset({"avatars", "documents"})


@router.get("/{bucket}/{filename:path}")
async def get_file(
    bucket: str,
    filename: str,
    user: UserContext | None = Depends(get_optional_user)
):
    """Serve files uploaded to local storage."""

    if bucket not in ALLOWED_BUCKETS:
        raise HTTPException(status_code=403, detail="Invalid storage bucket")

    # Authorization checks
    if bucket != "avatars":
        if not user:
            raise HTTPException(status_code=401, detail="Authentication required for this bucket")

        # Tenant isolation across all protected buckets
        parts = filename.replace("\\", "/").split("/")
        if not parts or parts[0] != user.tenant_id:
            raise HTTPException(status_code=403, detail="Cross-tenant access forbidden")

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

    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    return FileResponse(file_path)
