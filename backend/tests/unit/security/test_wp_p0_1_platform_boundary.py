"""WP-P0-1: Platform Authorization Boundary & Cross-Tenant Lockdown Tests.

Covers:
- AUTHZ-CRIT-01: Tenant ADMIN/OWNER blocked from master feature flags, killswitches,
  flag history, and cross-tenant workspace feature flag evaluation/overrides.
- AUTHZ-CRIT-02: Tenant ADMIN/OWNER blocked from reading non-member workspaces and
  suspending/unsuspending workspaces.
- ADMIN-HIGH-01: DB User.role re-verification and demo_simulated rejection on
  require_platform_admin().
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from backend.api.v1.routes.feature_flags import router as ff_router
from backend.api.v1.routes.feature_flags import workspace_ff_router
from backend.api.v1.routes.workspaces import router as ws_router
from backend.core.auth.context import UserContext
from backend.core.dependencies.auth import get_current_user
from backend.core.exceptions.handlers import get_exception_handlers
from backend.core.dependencies.database import (
    get_db,
    get_feature_flag_evaluation_service,
    get_feature_flag_management_service,
    get_workspace_management_service,
    get_workspace_member_repository,
)
from backend.core.permissions.rbac import Role
from backend.models.entities.workspace import Workspace, WorkspaceStatus
from backend.models.entities.workspace_member import MemberStatus, WorkspaceMember


def _build_test_app(user_ctx: UserContext, db_user: SimpleNamespace | None, member: WorkspaceMember | None = None):
    app = FastAPI()
    for exc_class, handler in get_exception_handlers():
        app.add_exception_handler(exc_class, handler)
    app.include_router(ff_router, prefix="/api/v1")
    app.include_router(workspace_ff_router, prefix="/api/v1")
    app.include_router(ws_router, prefix="/api/v1")

    mock_session = AsyncMock()
    exec_result = MagicMock()
    exec_result.scalar_one_or_none.return_value = db_user
    mock_session.execute.return_value = exec_result

    mock_member_repo = AsyncMock()
    mock_member_repo.get_membership.return_value = member

    mock_ff_mgmt = AsyncMock()
    mock_ff_mgmt.create_flag.return_value = SimpleNamespace(
        id=uuid.uuid4(),
        key="test_flag",
        name="Test Flag",
        description=None,
        category="SYSTEM",
        lifecycle_state="ACTIVE",
        flag_type="BOOLEAN",
        default_enabled=True,
        is_killswitch_active=False,
        prerequisite_flag_keys=[],
        default_variant_json={},
        target_environments="production",
        version=1,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    mock_ff_mgmt.toggle_killswitch.return_value = mock_ff_mgmt.create_flag.return_value
    mock_ff_mgmt.get_history.return_value = []

    mock_ff_eval = AsyncMock()
    mock_ff_eval.evaluate_all_flags_for_workspace.return_value = {}

    now = datetime.now(UTC)
    ws_id = uuid.uuid4()
    mock_ws = Workspace(
        id=ws_id,
        name="Victim Workspace",
        slug="victim-ws",
        status=WorkspaceStatus.ACTIVE.value,
        provisioning_status="READY",
    )
    mock_ws.updated_at = now
    mock_ws.suspended_at = None

    mock_ws_mgmt = AsyncMock()
    mock_ws_mgmt.workspace_member_repo = mock_member_repo
    mock_ws_mgmt.workspace_repo = AsyncMock()
    mock_ws_mgmt.workspace_repo.get_by_id.return_value = mock_ws
    mock_ws_mgmt.suspend_workspace.return_value = mock_ws

    app.dependency_overrides[get_current_user] = lambda: user_ctx
    app.dependency_overrides[get_db] = lambda: mock_session
    app.dependency_overrides[get_workspace_member_repository] = lambda: mock_member_repo
    app.dependency_overrides[get_feature_flag_management_service] = lambda: mock_ff_mgmt
    app.dependency_overrides[get_feature_flag_evaluation_service] = lambda: mock_ff_eval
    app.dependency_overrides[get_workspace_management_service] = lambda: mock_ws_mgmt

    return app, mock_ff_mgmt, mock_ws_mgmt, ws_id, now


@pytest.mark.parametrize("role", [Role.ADMIN, Role.OWNER, Role.MEMBER])
def test_tenant_roles_blocked_from_master_feature_flags_and_killswitch(role: Role):
    uid = uuid.uuid4()
    ctx = UserContext(id=uid, email="tenant@acme.com", role=role, tenant_id=str(uuid.uuid4()))
    db_user = SimpleNamespace(id=uid, is_active=True, is_deleted=False, role=role.value)
    app, mock_ff_mgmt, _, _, _ = _build_test_app(ctx, db_user)
    client = TestClient(app)

    r1 = client.post("/api/v1/feature-flags", json={"key": "f1", "name": "F1"})
    r2 = client.patch("/api/v1/feature-flags/f1", json={"name": "F1 Updated"})
    r3 = client.post("/api/v1/feature-flags/f1/killswitch", json={"is_active": True, "reason": "test"})
    r4 = client.get("/api/v1/feature-flags/f1/history")

    assert r1.status_code == 403
    assert r2.status_code == 403
    assert r3.status_code == 403
    assert r4.status_code == 403
    mock_ff_mgmt.create_flag.assert_not_called()
    mock_ff_mgmt.toggle_killswitch.assert_not_called()


def test_tenant_admin_blocked_from_cross_tenant_workspace_feature_flags():
    uid = uuid.uuid4()
    tenant_a = uuid.uuid4()
    tenant_b = uuid.uuid4()
    ctx = UserContext(id=uid, email="admin@tenanta.com", role=Role.ADMIN, tenant_id=str(tenant_a))
    db_user = SimpleNamespace(id=uid, is_active=True, is_deleted=False, role="admin")
    # Not a member of tenant_b
    app, mock_ff_mgmt, _, _, _ = _build_test_app(ctx, db_user, member=None)
    mock_ff_mgmt.set_workspace_rule.side_effect = None
    client = TestClient(app)

    r_eval = client.get(f"/api/v1/workspaces/{tenant_b}/feature-flags")
    assert r_eval.status_code == 404

    r_single = client.get(f"/api/v1/workspaces/{tenant_b}/feature-flags/f1/evaluate")
    assert r_single.status_code == 404

    # Verify route passes is_platform_admin=False to service for tenant Role.ADMIN
    client.put(f"/api/v1/workspaces/{tenant_b}/feature-flags/f1", json={"is_enabled": True})
    assert mock_ff_mgmt.set_workspace_rule.call_args.kwargs["is_platform_admin"] is False

    client.delete(f"/api/v1/workspaces/{tenant_b}/feature-flags/f1")
    assert mock_ff_mgmt.delete_workspace_rule.call_args.kwargs["is_platform_admin"] is False


@pytest.mark.parametrize("role", [Role.ADMIN, Role.OWNER, Role.MEMBER])
def test_tenant_roles_blocked_from_cross_tenant_workspace_read_and_suspend(role: Role):
    uid = uuid.uuid4()
    ctx = UserContext(id=uid, email="attacker@tenanta.com", role=role, tenant_id=str(uuid.uuid4()))
    db_user = SimpleNamespace(id=uid, is_active=True, is_deleted=False, role=role.value)
    app, _, mock_ws_mgmt, victim_ws_id, now = _build_test_app(ctx, db_user, member=None)
    client = TestClient(app)

    r_get = client.get(f"/api/v1/workspaces/{victim_ws_id}")
    r_susp = client.post(
        f"/api/v1/workspaces/{victim_ws_id}/suspend",
        json={
            "expected_updated_at": now.isoformat(),
            "confirmation_name": "Victim Workspace",
            "reason_code": "ABUSE",
        },
    )
    r_unsusp = client.post(
        f"/api/v1/workspaces/{victim_ws_id}/unsuspend",
        json={"expected_updated_at": now.isoformat()},
    )

    assert r_get.status_code == 404
    assert r_susp.status_code == 403
    assert r_unsusp.status_code == 403
    mock_ws_mgmt.suspend_workspace.assert_not_called()
    mock_ws_mgmt.unsuspend_workspace.assert_not_called()


def test_platform_admin_demo_simulated_or_non_platform_db_role_rejected():
    uid = uuid.uuid4()
    # Case 1: demo_simulated=True
    sim_ctx = UserContext(
        id=uid,
        email="demo@raguard.ai",
        role=Role.PLATFORM_ADMIN,
        demo_simulated=True,
    )
    db_platform = SimpleNamespace(id=uid, is_active=True, is_deleted=False, role="platform_admin")
    app1, _, mock_ws_mgmt1, victim_ws_id, now = _build_test_app(sim_ctx, db_platform)
    c1 = TestClient(app1)
    assert c1.post("/api/v1/feature-flags", json={"key": "f1", "name": "F1"}).status_code == 403
    assert c1.post(
        f"/api/v1/workspaces/{victim_ws_id}/suspend",
        json={
            "expected_updated_at": now.isoformat(),
            "confirmation_name": "Victim Workspace",
            "reason_code": "ABUSE",
        },
    ).status_code == 403
    mock_ws_mgmt1.suspend_workspace.assert_not_called()

    # Case 2: JWT says PLATFORM_ADMIN, DB User.role was demoted to 'member'
    stale_ctx = UserContext(id=uid, email="demoted@raguard.ai", role=Role.PLATFORM_ADMIN)
    db_demoted = SimpleNamespace(id=uid, is_active=True, is_deleted=False, role="member")
    app2, _, _, _, _ = _build_test_app(stale_ctx, db_demoted)
    c2 = TestClient(app2)
    assert c2.post("/api/v1/feature-flags", json={"key": "f1", "name": "F1"}).status_code == 403


def test_verified_platform_admin_succeeds_on_platform_endpoints():
    uid = uuid.uuid4()
    ctx = UserContext(id=uid, email="root@raguard.ai", role=Role.PLATFORM_ADMIN)
    db_platform = SimpleNamespace(id=uid, is_active=True, is_deleted=False, role="platform_admin")
    app, mock_ff_mgmt, mock_ws_mgmt, victim_ws_id, now = _build_test_app(ctx, db_platform)
    client = TestClient(app)

    assert client.post("/api/v1/feature-flags", json={"key": "f1", "name": "F1"}).status_code == 201
    assert mock_ff_mgmt.create_flag.call_args.kwargs["is_platform_admin"] is True

    assert client.post(
        f"/api/v1/workspaces/{victim_ws_id}/suspend",
        json={
            "expected_updated_at": now.isoformat(),
            "confirmation_name": "Victim Workspace",
            "reason_code": "ABUSE",
        },
    ).status_code == 200
    assert mock_ws_mgmt.suspend_workspace.call_args.kwargs["is_platform_admin"] is True


@pytest.mark.asyncio
async def test_workspaces_resolve_verified_platform_admin_rejects_simulated_and_demoted():
    from backend.api.v1.routes.workspaces import _resolve_verified_platform_admin

    uid = uuid.uuid4()
    sim_ctx = UserContext(id=uid, email="demo@raguard.ai", role=Role.PLATFORM_ADMIN, demo_simulated=True)
    db = AsyncMock()
    assert await _resolve_verified_platform_admin(db, sim_ctx) is False

    demoted_ctx = UserContext(id=uid, email="demoted@raguard.ai", role=Role.PLATFORM_ADMIN)
    res = MagicMock()
    res.scalar_one_or_none.return_value = SimpleNamespace(id=uid, is_active=True, is_deleted=False, role="member")
    db.execute.return_value = res
    assert await _resolve_verified_platform_admin(db, demoted_ctx) is False

    real_ctx = UserContext(id=uid, email="root@raguard.ai", role=Role.PLATFORM_ADMIN)
    res.scalar_one_or_none.return_value = SimpleNamespace(id=uid, is_active=True, is_deleted=False, role="platform_admin")
    assert await _resolve_verified_platform_admin(db, real_ctx) is True


def test_master_feature_flags_list_and_get_require_platform_admin():
    uid = uuid.uuid4()
    member_ctx = UserContext(id=uid, email="m@tenanta.com", role=Role.MEMBER, tenant_id=str(uuid.uuid4()))
    db_member = SimpleNamespace(id=uid, is_active=True, is_deleted=False, role="member")
    app_m, _, _, _, _ = _build_test_app(member_ctx, db_member)
    cm = TestClient(app_m)
    assert cm.get("/api/v1/feature-flags").status_code == 403
    assert cm.get("/api/v1/feature-flags/f1").status_code == 403

    pa_ctx = UserContext(id=uid, email="root@raguard.ai", role=Role.PLATFORM_ADMIN)
    db_pa = SimpleNamespace(id=uid, is_active=True, is_deleted=False, role="platform_admin")
    app_pa, _, _, _, _ = _build_test_app(pa_ctx, db_pa)
    from backend.core.dependencies.database import get_feature_flag_repository
    mock_repo = AsyncMock()
    mock_repo.list_active_flags.return_value = []
    mock_repo.get_by_key.return_value = None
    app_pa.dependency_overrides[get_feature_flag_repository] = lambda: mock_repo
    cpa = TestClient(app_pa)
    assert cpa.get("/api/v1/feature-flags").status_code == 200
    assert cpa.get("/api/v1/feature-flags/missing").status_code == 404


@pytest.mark.asyncio
async def test_h1_workspace_dependencies_and_doc_membership_require_db_verified_platform_admin():
    from fastapi import HTTPException
    from backend.core.dependencies.workspace import (
        get_workspace_member_or_raise,
        require_workspace_admin_or_owner,
    )
    from backend.document.api.routes import _require_doc_membership

    uid = uuid.uuid4()
    ws_id = uuid.uuid4()
    sim_ctx = UserContext(id=uid, email="sim@raguard.ai", role=Role.PLATFORM_ADMIN, demo_simulated=True)
    stale_ctx = UserContext(id=uid, email="demoted@raguard.ai", role=Role.PLATFORM_ADMIN)
    real_ctx = UserContext(id=uid, email="root@raguard.ai", role=Role.PLATFORM_ADMIN)

    db = AsyncMock()
    res = MagicMock()
    db.execute.return_value = res

    # Simulated PLATFORM_ADMIN denied on all 3 shared/document helpers
    for fn in (
        lambda: get_workspace_member_or_raise(ws_id, sim_ctx, db),
        lambda: require_workspace_admin_or_owner(ws_id, sim_ctx, db),
        lambda: _require_doc_membership(str(ws_id), sim_ctx, db),
    ):
        with pytest.raises(HTTPException) as exc:
            await fn()
        assert exc.value.status_code == 403

    # Demoted DB user with stale PLATFORM_ADMIN JWT denied
    res.scalar_one_or_none.return_value = SimpleNamespace(id=uid, is_active=True, is_deleted=False, role="member")
    for fn in (
        lambda: get_workspace_member_or_raise(ws_id, stale_ctx, db),
        lambda: require_workspace_admin_or_owner(ws_id, stale_ctx, db),
        lambda: _require_doc_membership(str(ws_id), stale_ctx, db),
    ):
        with pytest.raises(HTTPException) as exc:
            await fn()
        assert exc.value.status_code == 403

    # Active DB-verified PLATFORM_ADMIN allowed
    res.scalar_one_or_none.return_value = SimpleNamespace(id=uid, is_active=True, is_deleted=False, role="platform_admin")
    assert await get_workspace_member_or_raise(ws_id, real_ctx, db) is None
    assert await require_workspace_admin_or_owner(ws_id, real_ctx, db) is None
    assert await _require_doc_membership(str(ws_id), real_ctx, db) is None


@pytest.mark.asyncio
async def test_h1_users_deletion_eligibility_and_quota_routes_enforce_db_platform_admin():
    from fastapi import HTTPException
    from backend.api.v1.routes.users import check_user_deletion_eligibility
    from backend.modules.analytics.api.quota_routes import get_quota, update_quota
    from backend.modules.analytics.schemas.analytics_dto import TenantQuotaUpdateDTO

    caller_id = uuid.uuid4()
    other_id = uuid.uuid4()
    ws_id = uuid.uuid4()

    sim_ctx = UserContext(id=caller_id, email="sim@raguard.ai", role=Role.PLATFORM_ADMIN, demo_simulated=True)
    stale_ctx = UserContext(id=caller_id, email="demoted@raguard.ai", role=Role.PLATFORM_ADMIN)
    real_ctx = UserContext(id=caller_id, email="root@raguard.ai", role=Role.PLATFORM_ADMIN)

    db = AsyncMock()
    res = MagicMock()
    res.scalar_one_or_none.return_value = SimpleNamespace(id=caller_id, is_active=True, is_deleted=False, role="member")
    db.execute.return_value = res

    for bad_ctx in (sim_ctx, stale_ctx):
        with pytest.raises(HTTPException) as exc:
            await check_user_deletion_eligibility(str(other_id), current_user=bad_ctx, db=db)
        assert exc.value.status_code == 403

        with pytest.raises(HTTPException) as exc:
            await get_quota(str(ws_id), auth=bad_ctx, session=db)
        assert exc.value.status_code == 403

        with pytest.raises(HTTPException) as exc:
            await update_quota(str(ws_id), TenantQuotaUpdateDTO(monthly_token_limit=1000), auth=bad_ctx, session=db)
        assert exc.value.status_code == 403

    # Genuine active DB PLATFORM_ADMIN allowed on deletion eligibility
    from unittest.mock import patch
    res.scalar_one_or_none.return_value = SimpleNamespace(id=caller_id, is_active=True, is_deleted=False, role="platform_admin")
    with patch("backend.services.user_lifecycle.UserLifecycleService.validate_user_deletion_eligibility") as mock_elig:
        mock_elig.return_value = SimpleNamespace(eligible=True, rejection_code=None, rejection_reason=None, details={})
        out = await check_user_deletion_eligibility(str(other_id), current_user=real_ctx, db=db)
        assert out["eligible"] is True


def test_h1_ai_and_compliance_routes_reject_simulated_and_demoted_platform_admin():
    from backend.ai.api.routes import router as ai_router
    from backend.ai.api.dependencies import get_llm_manager, get_namespace_resolver
    from backend.modules.security.api.compliance_routes import router as sec_router
    from backend.core.dependencies.auth import get_current_user
    from backend.core.dependencies.database import get_db
    from backend.core.exceptions import get_exception_handlers

    uid = uuid.uuid4()
    sim_ctx = UserContext(id=uid, email="sim@raguard.ai", role=Role.PLATFORM_ADMIN, demo_simulated=True)
    stale_ctx = UserContext(id=uid, email="demoted@raguard.ai", role=Role.PLATFORM_ADMIN)
    real_ctx = UserContext(id=uid, email="root@raguard.ai", role=Role.PLATFORM_ADMIN)

    def _make_client(ctx, db_role):
        app = FastAPI()
        for exc_class, handler in get_exception_handlers():
            app.add_exception_handler(exc_class, handler)
        app.include_router(ai_router)
        app.include_router(sec_router)

        db = AsyncMock()
        res = MagicMock()
        res.scalar_one_or_none.return_value = SimpleNamespace(id=uid, is_active=True, is_deleted=False, role=db_role)
        db.execute.return_value = res

        mock_mgr = AsyncMock()
        mock_mgr.detailed_health_check.return_value = {"ok": True}
        mock_resolver = MagicMock()
        mock_resolver.redis = AsyncMock()

        app.dependency_overrides[get_current_user] = lambda: ctx
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_llm_manager] = lambda: mock_mgr
        app.dependency_overrides[get_namespace_resolver] = lambda: mock_resolver
        return TestClient(app)

    for bad_client in (_make_client(sim_ctx, "platform_admin"), _make_client(stale_ctx, "member")):
        assert bad_client.get("/ai/health").status_code == 403
        assert bad_client.delete("/ai/cache/namespace").status_code == 403
        assert bad_client.get(f"/security/v1/audit/{uuid.uuid4()}").status_code == 403

    good_client = _make_client(real_ctx, "platform_admin")
    assert good_client.get("/ai/health").status_code == 200
    assert good_client.delete("/ai/cache/namespace").status_code == 204
    assert good_client.get(f"/security/v1/audit/{uuid.uuid4()}").status_code == 200


@pytest.mark.asyncio
async def test_h1_monitoring_metrics_rejects_demo_simulated_and_demoted_platform_admin(monkeypatch):
    from fastapi import HTTPException
    from starlette.requests import Request
    from backend.observability.monitoring.routes import require_metrics_access

    monkeypatch.setenv("APP_ENVIRONMENT", "production")
    monkeypatch.delenv("METRICS_AUTH_TOKEN", raising=False)

    uid = uuid.uuid4()
    sim_ctx = UserContext(id=uid, email="sim@raguard.ai", role=Role.PLATFORM_ADMIN, demo_simulated=True)
    stale_ctx = UserContext(id=uid, email="demoted@raguard.ai", role=Role.PLATFORM_ADMIN)
    real_ctx = UserContext(id=uid, email="root@raguard.ai", role=Role.PLATFORM_ADMIN)

    def _req(ctx):
        r = Request({"type": "http", "method": "GET", "path": "/metrics", "headers": []})
        r.state.user_context = ctx
        return r

    with pytest.raises(HTTPException) as exc:
        await require_metrics_access(_req(sim_ctx))
    assert exc.value.status_code == 401

    async def _fake_session_gen(db_role):
        db = AsyncMock()
        res = MagicMock()
        res.scalar_one_or_none.return_value = SimpleNamespace(id=uid, is_active=True, is_deleted=False, role=db_role)
        db.execute.return_value = res
        yield db

    monkeypatch.setattr("backend.database.engine.get_async_session", lambda: _fake_session_gen("member"))
    with pytest.raises(HTTPException) as exc:
        await require_metrics_access(_req(stale_ctx))
    assert exc.value.status_code == 401

    monkeypatch.setattr("backend.database.engine.get_async_session", lambda: _fake_session_gen("platform_admin"))
    await require_metrics_access(_req(real_ctx))


def test_l1_join_code_demo_simulated_platform_admin_rejected():
    uid = uuid.uuid4()
    ws_id = uuid.uuid4()
    sim_pa = UserContext(
        id=uid,
        email="sim@raguard.ai",
        role=Role.PLATFORM_ADMIN,
        is_verified=True,
        demo_simulated=True,
    )
    db_pa = SimpleNamespace(id=uid, is_active=True, is_deleted=False, role="platform_admin")
    app, _, _, _, _ = _build_test_app(sim_pa, db_pa)
    c = TestClient(app)
    resp = c.post(f"/api/v1/workspaces/{ws_id}/join-code/generate")
    assert resp.status_code == 403
