"""Targeted security tests for SEC-01, SEC-02, and SEC-03 hardening."""

import datetime
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, status
from httpx import ASGITransport, AsyncClient

from backend.core.auth.context import UserContext
from backend.core.dependencies.auth import get_current_user, get_optional_user
from backend.core.dependencies.database import get_db
from backend.core.exceptions.auth import AuthenticationException, InsufficientRoleException
from backend.core.permissions.rbac import Role
from backend.document.api.routes import router as document_router
from backend.document.models.status import DocumentStatus
from backend.document.schemas import DocumentListResponse, ProcessingStatusResponse
from backend.models.entities.workspace_member import MemberStatus, WorkspaceMember
from backend.modules.vector.api.dependencies import get_vector_service
from backend.modules.vector.api.routes import router as vector_router


def _build_test_app() -> FastAPI:
    app = FastAPI()

    @app.exception_handler(InsufficientRoleException)
    async def insufficient_role_handler(request, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=status.HTTP_403_FORBIDDEN, content={"detail": str(exc)})

    @app.exception_handler(AuthenticationException)
    async def auth_exception_handler(request, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=status.HTTP_401_UNAUTHORIZED, content={"detail": str(exc)})

    mock_session = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = []
    mock_session.execute.return_value = mock_result
    app.dependency_overrides[get_db] = lambda: mock_session
    app.include_router(document_router, prefix="/api/v1")
    app.include_router(vector_router, prefix="/api/v1")
    return app


def _make_user(role: Role, tenant_id: str | None) -> UserContext:
    ws_uuid = None
    if tenant_id:
        try:
            ws_uuid = uuid.UUID(tenant_id)
        except ValueError:
            ws_uuid = None
    return UserContext(
        id=uuid.uuid4(),
        email="user@test.com",
        role=role.value,
        workspace_id=ws_uuid,
        tenant_id=tenant_id,
    )


def _active_member(ws_id: uuid.UUID, user_id: uuid.UUID, role: str = "MEMBER") -> WorkspaceMember:
    return WorkspaceMember(
        id=uuid.uuid4(),
        workspace_id=ws_id,
        user_id=user_id,
        role=role,
        status=MemberStatus.ACTIVE.value,
        is_deleted=False,
    )


@pytest.fixture(autouse=True)
def _mock_rate_limiter():
    with patch("backend.cache.rate_limit.RateLimiter.check_limit", new_callable=AsyncMock) as m:
        m.return_value = {"current": 1, "limit": 100, "remaining": 99, "reset_seconds": 60}
        yield m


# ==============================================================================
# SEC-01: remove_document_metadata_key fail-closed tenant UUID validation
# ==============================================================================


@pytest.mark.asyncio
async def test_sec01_remove_metadata_key_rejects_malformed_tenant_uuid():
    app = _build_test_app()
    user = _make_user(Role.MEMBER, "not-a-valid-uuid")
    app.dependency_overrides[get_current_user] = lambda: user

    with patch("backend.repositories.workspace_member.WorkspaceMemberRepository.get_membership", new_callable=AsyncMock) as mock_mem:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.delete(f"/api/v1/documents/{uuid.uuid4()}/metadata/author")
        assert resp.status_code == 403
        mock_mem.assert_not_awaited()


@pytest.mark.asyncio
async def test_sec01_remove_metadata_key_rejects_missing_tenant_and_revoked_member():
    app = _build_test_app()
    user_no_tenant = _make_user(Role.MEMBER, None)
    app.dependency_overrides[get_current_user] = lambda: user_no_tenant

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.delete(f"/api/v1/documents/{uuid.uuid4()}/metadata/author")
        assert resp.status_code == 401

    ws_id = uuid.uuid4()
    user_revoked = _make_user(Role.MEMBER, str(ws_id))
    app.dependency_overrides[get_current_user] = lambda: user_revoked
    with patch("backend.repositories.workspace_member.WorkspaceMemberRepository.get_membership", new_callable=AsyncMock, return_value=None):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.delete(f"/api/v1/documents/{uuid.uuid4()}/metadata/author")
        assert resp.status_code == 403


@pytest.mark.asyncio
async def test_sec01_remove_metadata_key_allows_active_member():
    app = _build_test_app()
    ws_id = uuid.uuid4()
    user = _make_user(Role.MEMBER, str(ws_id))
    app.dependency_overrides[get_current_user] = lambda: user

    with patch("backend.repositories.workspace_member.WorkspaceMemberRepository.get_membership", new_callable=AsyncMock, return_value=_active_member(ws_id, user.id)), \
         patch("backend.document.services.metadata_service.MetadataService.remove_metadata_key", new_callable=AsyncMock, return_value={"remaining": "ok"}), \
         patch("backend.document.workers.metadata_sync.sync_document_metadata_to_vectors_job.apply_async"):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.delete(f"/api/v1/documents/{uuid.uuid4()}/metadata/author")
        assert resp.status_code == 200


# ==============================================================================
# SEC-02: Non-admin document routes enforce live WorkspaceMember check
# ==============================================================================


DOC_NON_ADMIN_CASES = [
    ("POST", "/api/v1/documents/upload", {"files": {"file": ("a.txt", b"hello", "text/plain")}}),
    ("POST", "/api/v1/documents/urls", {"json": {"url": "https://example.com"}}),
    ("POST", "/api/v1/documents/{doc_id}/refresh", {}),
    ("GET", "/api/v1/documents/{doc_id}/status", {}),
    ("GET", "/api/v1/documents/{doc_id}", {}),
    ("GET", "/api/v1/documents/{doc_id}/download", {}),
    ("GET", "/api/v1/documents/{doc_id}/extracted-text", {}),
    ("GET", "/api/v1/documents", {}),
    ("POST", "/api/v1/documents/{doc_id}/retry", {}),
    ("POST", "/api/v1/documents/{doc_id}/reingest", {}),
    ("POST", "/api/v1/documents/{doc_id}/versions", {"files": {"file": ("v2.txt", b"v2", "text/plain")}}),
    ("PUT", "/api/v1/documents/{doc_id}/metadata", {"json": {"metadata": {"k": "v"}}}),
    ("PATCH", "/api/v1/documents/{doc_id}/metadata", {"json": {"metadata": {"k": "v"}}}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path_tpl,kwargs", DOC_NON_ADMIN_CASES)
async def test_sec02_non_admin_document_routes_reject_revoked_and_malformed_tenant(method, path_tpl, kwargs):
    app = _build_test_app()
    ws_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    path = path_tpl.format(doc_id=doc_id)

    # 1. Revoked / non-member user with valid OWNER JWT role is still blocked (403)
    revoked_user = _make_user(Role.OWNER, str(ws_id))
    app.dependency_overrides[get_current_user] = lambda: revoked_user
    with patch("backend.repositories.workspace_member.WorkspaceMemberRepository.get_membership", new_callable=AsyncMock, return_value=None) as mock_mem:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.request(method, path, **kwargs)
        assert resp.status_code == 403, f"{method} {path} returned {resp.status_code}"
        mock_mem.assert_awaited()

    # 2. Malformed non-UUID tenant_id fails closed (403)
    bad_tenant_user = _make_user(Role.OWNER, "bad-tenant-id")
    app.dependency_overrides[get_current_user] = lambda: bad_tenant_user
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.request(method, path, **kwargs)
    assert resp.status_code == 403, f"{method} {path} returned {resp.status_code} on malformed tenant"


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [Role.OWNER, Role.ADMIN, Role.MEMBER])
async def test_sec02_active_owner_admin_member_can_access_document_routes(role):
    app = _build_test_app()
    ws_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    user = _make_user(role, str(ws_id))
    app.dependency_overrides[get_current_user] = lambda: user

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    with patch("backend.repositories.workspace_member.WorkspaceMemberRepository.get_membership", new_callable=AsyncMock, return_value=_active_member(ws_id, user.id, role.value)), \
         patch("backend.document.services.document_service.DocumentService.list_documents", new_callable=AsyncMock, return_value=DocumentListResponse(items=[], total=0, page=1, page_size=20, pages=1)), \
         patch("backend.document.services.document_service.DocumentService.get_status", new_callable=AsyncMock, return_value=ProcessingStatusResponse(document_id=doc_id, status=DocumentStatus.READY.value, current_step="ready", progress_percent=100, retry_count=0, error_code=None, error_message=None, updated_at=now_utc)), \
         patch("backend.document.services.metadata_service.MetadataService.patch_metadata", new_callable=AsyncMock, return_value={"k": "v"}), \
         patch("backend.document.workers.metadata_sync.sync_document_metadata_to_vectors_job.apply_async"):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get("/api/v1/documents")).status_code == 200
            assert (await client.get(f"/api/v1/documents/{doc_id}/status")).status_code == 200
            assert (await client.patch(f"/api/v1/documents/{doc_id}/metadata", json={"metadata": {"k": "v"}})).status_code == 200


# ==============================================================================
# SEC-03: Vector read routes enforce VIEWER role + live WorkspaceMember check
# ==============================================================================


VECTOR_READ_PATHS = [
    "/api/v1/vectors/document/{doc_id}",
    "/api/v1/vectors/health",
    "/api/v1/vectors/collections",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("path_tpl", VECTOR_READ_PATHS)
async def test_sec03_vector_read_routes_enforce_auth_role_and_membership(path_tpl):
    app = _build_test_app()
    doc_id = uuid.uuid4()
    path = path_tpl.format(doc_id=doc_id)

    mock_vec_svc = MagicMock()
    mock_vec_svc.provider = MagicMock()
    mock_vec_svc.provider.check_connection = AsyncMock(return_value=True)
    mock_vec_svc.get_tenant_summary = AsyncMock(return_value={"collections": [], "total_points_stored": 0})
    app.dependency_overrides[get_vector_service] = lambda: mock_vec_svc

    # 1. Unauthenticated -> 401
    def _unauth():
        raise AuthenticationException("Not authenticated")

    app.dependency_overrides[get_current_user] = _unauth
    app.dependency_overrides[get_optional_user] = lambda: None
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(path)).status_code == 401

    # 2. Platform diagnostic role -> 403
    ws_id = uuid.uuid4()
    diag_user = _make_user(Role.PLATFORM_SUPPORT, str(ws_id))
    app.dependency_overrides[get_current_user] = lambda: diag_user
    app.dependency_overrides[get_optional_user] = lambda: diag_user
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(path)).status_code == 403

    # 3. Malformed tenant_id -> 403
    bad_user = _make_user(Role.MEMBER, "bad-tenant")
    app.dependency_overrides[get_current_user] = lambda: bad_user
    app.dependency_overrides[get_optional_user] = lambda: bad_user
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(path)).status_code == 403

    # 4. Revoked / non-member -> 403
    revoked_user = _make_user(Role.MEMBER, str(ws_id))
    app.dependency_overrides[get_current_user] = lambda: revoked_user
    app.dependency_overrides[get_optional_user] = lambda: revoked_user
    with patch("backend.repositories.workspace_member.WorkspaceMemberRepository.get_membership", new_callable=AsyncMock, return_value=None):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get(path)).status_code == 403

    # 5. Active MEMBER -> 200 (and VIEWER is rejected)
    with pytest.raises(ValueError):
        Role.from_str("viewer")
    member_user = _make_user(Role.MEMBER, str(ws_id))
    app.dependency_overrides[get_current_user] = lambda: member_user
    app.dependency_overrides[get_optional_user] = lambda: member_user
    with patch("backend.repositories.workspace_member.WorkspaceMemberRepository.get_membership", new_callable=AsyncMock, return_value=_active_member(ws_id, member_user.id, "MEMBER")):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.get(path)).status_code == 200
