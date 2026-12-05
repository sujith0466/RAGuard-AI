"""WP-P1-2: Workspace Authorization, Peer-ADMIN, Branding, Metrics, Dashboard & WS Tests."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from backend.core.auth.context import UserContext
from backend.core.dependencies.auth import get_current_user
from backend.core.dependencies.database import get_db
from backend.core.exceptions.handlers import get_exception_handlers
from backend.core.permissions.rbac import Role
from backend.models.entities.workspace import Workspace, WorkspaceStatus
from backend.models.entities.workspace_member import MemberStatus, WorkspaceMember
from backend.observability.monitoring.routes import router as metrics_router
from backend.services.workspace.membership_service import (
    MembershipUnauthorizedError,
    WorkspaceMembershipService,
)
from backend.services.workspace.settings_service import (
    WorkspaceNotFoundError,
    WorkspaceSettingsService,
    WorkspaceUnauthorizedError,
)


@pytest.mark.asyncio
async def test_peer_admin_cannot_demote_or_remove_peer_admin():
    ws_id = uuid.uuid4()
    actor_uid = uuid.uuid4()
    peer_uid = uuid.uuid4()
    actor_mid = uuid.uuid4()
    peer_mid = uuid.uuid4()

    actor = WorkspaceMember(
        id=actor_mid, workspace_id=ws_id, user_id=actor_uid, role="ADMIN", status=MemberStatus.ACTIVE.value
    )
    peer = WorkspaceMember(
        id=peer_mid, workspace_id=ws_id, user_id=peer_uid, role="ADMIN", status=MemberStatus.ACTIVE.value, version=1
    )
    peer.user = None

    member_repo = AsyncMock()
    member_repo.session = AsyncMock()
    member_repo.get_membership.return_value = actor
    member_repo.get_by_id_for_update.return_value = peer

    ws_repo = AsyncMock()
    ws_repo.get_by_id_for_update.return_value = Workspace(
        id=ws_id, name="Acme", slug="acme", status=WorkspaceStatus.ACTIVE.value
    )

    svc = WorkspaceMembershipService(member_repo=member_repo, workspace_repo=ws_repo)

    mock_session = AsyncMock()
    with pytest.raises(MembershipUnauthorizedError, match="peer ADMIN"):
        await svc.update_member_role(mock_session, ws_id, actor_uid, peer_mid, "MEMBER")

    with pytest.raises(MembershipUnauthorizedError, match="peer ADMIN"):
        await svc.remove_member(mock_session, ws_id, actor_uid, peer_mid)


@pytest.mark.asyncio
async def test_transfer_pending_actor_blocked_from_workspace_operations():
    ws_id = uuid.uuid4()
    actor_uid = uuid.uuid4()
    actor = WorkspaceMember(
        id=uuid.uuid4(),
        workspace_id=ws_id,
        user_id=actor_uid,
        role="MEMBER",
        status=MemberStatus.TRANSFER_PENDING.value,
    )
    member_repo = AsyncMock()
    member_repo.get_membership.return_value = actor
    svc = WorkspaceMembershipService(member_repo=member_repo, workspace_repo=AsyncMock())

    with pytest.raises(MembershipUnauthorizedError, match="Only active workspace members"):
        await svc._verify_actor_membership(ws_id, actor_uid)


@pytest.mark.asyncio
async def test_branding_preview_checks_membership_before_redis_and_history_blocks_member():
    ws_id = uuid.uuid4()
    outsider_uid = uuid.uuid4()
    member_uid = uuid.uuid4()

    member_repo = AsyncMock()
    member_repo.get_membership.return_value = None

    svc = WorkspaceSettingsService(
        settings_repo=AsyncMock(),
        history_repo=AsyncMock(),
        member_repo=member_repo,
        workspace_repo=AsyncMock(),
    )

    with pytest.raises(WorkspaceNotFoundError):
        await svc.get_resolved_branding(
            session=AsyncMock(),
            workspace_id=ws_id,
            user_id=outsider_uid,
            is_preview=True,
        )

    member_repo.get_membership.return_value = WorkspaceMember(
        workspace_id=ws_id,
        user_id=member_uid,
        role="MEMBER",
        status=MemberStatus.ACTIVE.value,
    )
    with pytest.raises(WorkspaceUnauthorizedError, match="OWNER or ADMIN"):
        await svc.get_history(workspace_id=ws_id, user_id=member_uid)


def test_metrics_requires_auth_in_production(monkeypatch):
    monkeypatch.setenv("APP_ENVIRONMENT", "production")
    monkeypatch.setenv("METRICS_AUTH_TOKEN", "prod-scrape-secret-token")

    app = FastAPI()
    app.include_router(metrics_router)
    client = TestClient(app)

    assert client.get("/metrics").status_code == 401
    assert client.get("/api/v1/metrics").status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer prod-scrape-secret-token"}).status_code == 200


def test_dashboard_rejects_member_and_missing_tenant():
    from backend.modules.dashboard.api.routes import router as dash_router

    app = FastAPI()
    for exc_class, handler in get_exception_handlers():
        app.add_exception_handler(exc_class, handler)
    app.include_router(dash_router, prefix="/api/v1/dashboard")

    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    member_ctx = UserContext(id=uid, email="m@acme.com", role=Role.MEMBER, tenant_id=str(ws_id))
    db_member = WorkspaceMember(
        workspace_id=ws_id, user_id=uid, role="MEMBER", status=MemberStatus.ACTIVE.value, is_deleted=False
    )

    mock_session = AsyncMock()
    res = MagicMock()
    res.scalar_one_or_none.return_value = db_member
    mock_session.execute.return_value = res

    app.dependency_overrides[get_current_user] = lambda: member_ctx
    app.dependency_overrides[get_db] = lambda: mock_session
    client = TestClient(app)

    r1 = client.get("/api/v1/dashboard/command-center")
    assert r1.status_code == 403

    no_ws_ctx = UserContext(id=uid, email="m@acme.com", role=Role.ADMIN, tenant_id=None)
    app.dependency_overrides[get_current_user] = lambda: no_ws_ctx
    assert client.get("/api/v1/dashboard/command-center").status_code == 403


def test_knowledge_health_rejects_stale_jwt_admin_when_db_member_demoted():
    from backend.modules.knowledge_health.api.routes import router as kh_router

    app = FastAPI()
    for exc_class, handler in get_exception_handlers():
        app.add_exception_handler(exc_class, handler)
    app.include_router(kh_router, prefix="/api/v1/knowledge-health")

    ws_id = uuid.uuid4()
    uid = uuid.uuid4()
    # JWT still says ADMIN, but DB row is now MEMBER
    stale_admin_ctx = UserContext(id=uid, email="demoted@acme.com", role=Role.ADMIN, tenant_id=str(ws_id))
    db_member = WorkspaceMember(
        workspace_id=ws_id, user_id=uid, role="MEMBER", status=MemberStatus.ACTIVE.value, is_deleted=False
    )
    mock_session = AsyncMock()
    res = MagicMock()
    res.scalar_one_or_none.return_value = db_member
    mock_session.execute.return_value = res

    app.dependency_overrides[get_current_user] = lambda: stale_admin_ctx
    app.dependency_overrides[get_db] = lambda: mock_session
    client = TestClient(app)

    r = client.delete(f"/api/v1/knowledge-health/purge/{uuid.uuid4()}")
    assert r.status_code == 403
