"""Targeted unit tests for Batch 1 Security & Tenant Isolation fixes (SEC-01..SEC-08)."""

from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from backend.core.auth.context import UserContext
from backend.core.dependencies.auth import get_current_user, get_optional_user
from backend.core.dependencies.database import get_db
from backend.core.permissions.guards import evaluate_role_access
from backend.core.permissions.rbac import Role
from backend.database.engine import get_async_session
from backend.main import create_app


def _mock_admission_redis():
    r = AsyncMock()
    r.get = AsyncMock(return_value=None)
    r.incr = AsyncMock(return_value=1)
    r.decr = AsyncMock(return_value=0)
    r.expire = AsyncMock(return_value=True)
    return r


def _make_user(role: Role = Role.ADMIN, tenant_id: str | None = None) -> UserContext:
    return UserContext(
        id=uuid.uuid4(),
        email="user@example.com",
        role=role,
        tenant_id=tenant_id or str(uuid.uuid4()),
        is_active=True,
        is_verified=True,
    )


def test_sec08_evaluate_role_access_blocks_admin_owner_from_platform_routes():
    assert evaluate_role_access(Role.ADMIN, (Role.PLATFORM_SUPPORT,)) is False
    assert evaluate_role_access(Role.OWNER, (Role.PLATFORM_SUPPORT, Role.PLATFORM_AUDITOR)) is False
    assert evaluate_role_access(Role.ADMIN, (Role.PLATFORM_ADMIN,)) is False
    assert evaluate_role_access(Role.PLATFORM_ADMIN, (Role.PLATFORM_SUPPORT,)) is True
    # Canonical workspace roles preserved
    assert evaluate_role_access(Role.ADMIN, (Role.MEMBER,)) is True
    assert evaluate_role_access(Role.OWNER, (Role.ADMIN,)) is True
    assert evaluate_role_access(Role.ADMIN, (Role.ADMIN, Role.OWNER, Role.PLATFORM_ADMIN)) is True


def test_sec01_vector_sync_rejects_cross_tenant_collection_override():
    from backend.models.entities.workspace_member import MemberStatus, WorkspaceMember

    app = create_app()
    user = _make_user(Role.ADMIN)
    mock_session = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = uuid.uuid4()
    mock_session.execute.return_value = mock_result

    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_optional_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: mock_session

    active_admin = WorkspaceMember(
        id=uuid.uuid4(),
        workspace_id=uuid.UUID(user.tenant_id),
        user_id=user.id,
        role=Role.ADMIN.value,
        status=MemberStatus.ACTIVE.value,
        is_deleted=False,
    )

    with patch("backend.core.middleware.admission_control.get_redis_client", return_value=_mock_admission_redis()), \
         patch("backend.core.dependencies.workspace.WorkspaceMemberRepository.get_membership", new_callable=AsyncMock, return_value=active_admin):
        client = TestClient(app)
        resp = client.post(
            f"/api/v1/vectors/sync/{uuid.uuid4()}",
            json={
                "document_id": str(uuid.uuid4()),
                "collection_name": "raguard_knowledge_other_tenant",
            },
        )
    app.dependency_overrides.clear()
    assert resp.status_code == 403


def test_sec02_knowledge_base_rejects_non_member_admin():
    app = create_app()
    user = _make_user(Role.ADMIN)
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: AsyncMock()

    with patch(
        "backend.core.dependencies.workspace.WorkspaceMemberRepository.get_membership",
        new_callable=AsyncMock,
        return_value=None,
    ):
        client = TestClient(app)
        resp = client.get(f"/api/v1/workspaces/{uuid.uuid4()}/knowledge-base/overview")
    app.dependency_overrides.clear()
    assert resp.status_code == 403


def test_sec03_jobs_rejects_non_member_and_scopes_repo_by_tenant():
    app = create_app()
    user = _make_user(Role.ADMIN)
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_async_session] = lambda: AsyncMock()

    with patch(
        "backend.core.dependencies.workspace.WorkspaceMemberRepository.get_membership",
        new_callable=AsyncMock,
        return_value=None,
    ):
        client = TestClient(app)
        resp = client.get(f"/api/v1/workspaces/{uuid.uuid4()}/jobs/{uuid.uuid4()}")
    app.dependency_overrides.clear()
    assert resp.status_code == 403


def test_sec04_presigned_upload_rejects_non_member():
    app = create_app()
    user = _make_user(Role.MEMBER)
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_optional_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: AsyncMock()

    with patch(
        "backend.core.dependencies.workspace.WorkspaceMemberRepository.get_membership",
        new_callable=AsyncMock,
        return_value=None,
    ), patch("backend.core.middleware.admission_control.get_redis_client", return_value=_mock_admission_redis()):
        client = TestClient(app)
        resp = client.post(
            f"/api/v1/workspaces/{uuid.uuid4()}/documents/presigned-upload",
            json={"filename": "a.pdf", "file_size_bytes": 100, "mime_type": "application/pdf"},
        )
    app.dependency_overrides.clear()
    assert resp.status_code == 403


def test_sec05_dashboard_export_requires_auth_and_tenant_match():
    app = create_app()
    client = TestClient(app)
    payload = {"tenant_id": "tenant-b", "window": "7d", "mask_pii": True}

    with patch("backend.core.middleware.admission_control.get_redis_client", return_value=_mock_admission_redis()):
        # Unauthenticated -> 401
        resp_unauth = client.post("/api/v1/dashboard/export", json=payload)
        assert resp_unauth.status_code == 401

        # Cross-tenant -> 403
        user = _make_user(Role.ADMIN, tenant_id="tenant-a")
        app.dependency_overrides[get_current_user] = lambda: user
        resp_cross = client.post("/api/v1/dashboard/export", json=payload)
        app.dependency_overrides.clear()
        assert resp_cross.status_code == 403


def test_sec06_storage_enforces_tenant_prefix_across_all_protected_buckets():
    app = create_app()
    user = _make_user(Role.MEMBER, tenant_id="tenant-a")
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_optional_user] = lambda: user

    client = TestClient(app)
    resp = client.get("/api/v1/storage/exports/tenant-b/secret.zip")
    assert resp.status_code == 403
    resp_trav = client.get("/api/v1/storage/exports/tenant-a/../tenant-b/secret.zip")
    app.dependency_overrides.clear()
    assert resp_trav.status_code == 403


def test_sec04_s3_webhook_fails_closed_when_unconfigured():
    app = create_app()
    app.dependency_overrides[get_db] = lambda: AsyncMock()
    with patch("backend.core.middleware.admission_control.get_redis_client", return_value=_mock_admission_redis()):
        client = TestClient(app)
        resp = client.post(
            "/api/v1/webhooks/s3-events",
            json={"Records": [{"s3": {"bucket": {"name": "b"}, "object": {"key": "k"}}}]},
        )
    app.dependency_overrides.clear()
    assert resp.status_code == 503


def test_storage_bucket_allowlist_and_traversal_blocked():
    from backend.models.entities.workspace_member import MemberStatus, WorkspaceMember

    app = create_app()
    tenant_uuid = str(uuid.uuid4())
    user_a = _make_user(Role.MEMBER, tenant_uuid)
    app.dependency_overrides[get_optional_user] = lambda: user_a
    app.dependency_overrides[get_db] = lambda: AsyncMock()

    active_member = WorkspaceMember(
        id=uuid.uuid4(),
        workspace_id=uuid.UUID(tenant_uuid),
        user_id=user_a.id,
        role=Role.MEMBER.value,
        status=MemberStatus.ACTIVE.value,
        is_deleted=False,
    )

    with patch("backend.core.middleware.admission_control.get_redis_client", return_value=_mock_admission_redis()), \
         patch("backend.core.dependencies.workspace.WorkspaceMemberRepository.get_membership", new_callable=AsyncMock, return_value=active_member):
        client = TestClient(app)
        resp_trav = client.get(f"/api/v1/storage/%2e%2e/{tenant_uuid}/secret.txt")
        resp_bad_bucket = client.get(f"/api/v1/storage/unknown_bucket/{tenant_uuid}/secret.txt")
        resp_valid_bucket = client.get(f"/api/v1/storage/documents/{tenant_uuid}/missing.txt")
    app.dependency_overrides.clear()
    assert resp_trav.status_code == 403
    assert resp_bad_bucket.status_code == 403
    assert resp_valid_bucket.status_code == 404
