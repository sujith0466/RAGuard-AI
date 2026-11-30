from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from fastapi.testclient import TestClient
import pytest

from backend.core.auth.context import UserContext
from backend.core.dependencies.auth import get_current_user
from backend.core.dependencies.database import get_workspace_provisioning_service
from backend.core.permissions.rbac import Role
from backend.main import create_app
from backend.models.entities.workspace import ProvisioningStatus, Workspace, WorkspaceStatus

app = create_app()


@pytest.fixture(autouse=True)
def bypass_admission_control(request):
    """Bypass Redis admission control and rate limiter in offline integration test environments."""
    async def _mock_dispatch(self, req, call_next):
        return await call_next(req)

    async def _mock_check_limit(*args, **kwargs):
        return {"current": 1, "limit": 5, "remaining": 4, "reset_seconds": 3600}

    if "rate_limit" in request.node.name:
        with patch(
            "backend.core.middleware.admission_control.AdmissionControlMiddleware.dispatch",
            new=_mock_dispatch,
        ):
            yield
        return

    with (
        patch(
            "backend.core.middleware.admission_control.AdmissionControlMiddleware.dispatch",
            new=_mock_dispatch,
        ),
        patch(
            "backend.cache.rate_limit.RateLimiter.check_limit",
            new=_mock_check_limit,
        ),
    ):
        yield

def get_mock_verified_user():
    return UserContext(
        id=uuid.uuid4(),
        email="test@example.com",
        role=Role.VIEWER,
        is_active=True,
        is_verified=True,
        supabase_id="mock-supabase-id",
    )

def get_mock_unverified_user():
    return UserContext(
        id=uuid.uuid4(),
        email="unverified@example.com",
        role=Role.VIEWER,
        is_active=True,
        is_verified=False,
        supabase_id="mock-supabase-id",
    )


from datetime import UTC, datetime


def test_create_workspace_success():
    mock_service = MagicMock()
    mock_ws = Workspace(
        id=uuid.uuid4(),
        name="Integration Corp",
        slug="integration-corp",
        description="Testing create",
        status=WorkspaceStatus.ACTIVE.value,
        provisioning_status=ProvisioningStatus.READY.value,
        updated_at=datetime.now(UTC),
    )
    mock_service.create_workspace = AsyncMock(return_value=mock_ws)

    app.dependency_overrides[get_current_user] = get_mock_verified_user
    app.dependency_overrides[get_workspace_provisioning_service] = lambda: mock_service
    client = TestClient(app)

    response = client.post(
        "/api/v1/workspaces",
        json={"name": "Integration Corp", "description": "Testing create"}
    )

    app.dependency_overrides.clear()

    assert response.status_code == 201
    data = response.json()
    assert data["success"] is True
    assert data["data"]["name"] == "Integration Corp"
    assert data["data"]["slug"] == "integration-corp"
    assert data["data"]["status"] == "ACTIVE"
    assert data["data"]["provisioning_status"] == "READY"


def test_create_workspace_unverified():
    app.dependency_overrides[get_current_user] = get_mock_unverified_user
    client = TestClient(app)

    response = client.post(
        "/api/v1/workspaces",
        json={"name": "Unverified Corp"}
    )

    app.dependency_overrides.clear()

    assert response.status_code == 403
    err_body = response.json()
    msg = err_body.get("error", {}).get("message", "") or err_body.get("detail", "")
    assert "Email verification required" in msg


def test_create_workspace_rejects_whitespace_and_short_names():
    app.dependency_overrides[get_current_user] = get_mock_verified_user
    client = TestClient(app)

    res_ws = client.post("/api/v1/workspaces", json={"name": "   "})
    res_short = client.post("/api/v1/workspaces", json={"name": " a "})
    res_desc = client.post("/api/v1/workspaces", json={"name": "Valid Name", "description": "x" * 1001})

    app.dependency_overrides.clear()

    assert res_ws.status_code == 422
    assert res_short.status_code == 422
    assert res_desc.status_code == 422


def test_create_workspace_trims_name_and_maps_quota_and_conflict():
    from backend.services.workspace.provisioning_service import (
        WorkspaceProvisioningConflictError,
        WorkspaceQuotaExceededError,
    )

    mock_service = MagicMock()
    mock_ws = Workspace(
        id=uuid.uuid4(),
        name="Trimmed Corp",
        slug="trimmed-corp",
        description="desc",
        status=WorkspaceStatus.ACTIVE.value,
        provisioning_status=ProvisioningStatus.READY.value,
        updated_at=datetime.now(UTC),
    )
    mock_service.create_workspace = AsyncMock(return_value=mock_ws)

    app.dependency_overrides[get_current_user] = get_mock_verified_user
    app.dependency_overrides[get_workspace_provisioning_service] = lambda: mock_service
    client = TestClient(app)

    res_ok = client.post("/api/v1/workspaces", json={"name": "  Trimmed Corp  ", "description": "  desc  "})
    assert res_ok.status_code == 201
    assert mock_service.create_workspace.await_args.kwargs["name"] == "Trimmed Corp"
    assert mock_service.create_workspace.await_args.kwargs["description"] == "desc"

    mock_service.create_workspace = AsyncMock(
        side_effect=WorkspaceQuotaExceededError("Maximum active owned workspaces limit (5) reached.")
    )
    res_quota = client.post("/api/v1/workspaces", json={"name": "Over Quota"})
    assert res_quota.status_code == 403

    mock_service.create_workspace = AsyncMock(
        side_effect=WorkspaceProvisioningConflictError("Concurrent conflict")
    )
    res_conflict = client.post("/api/v1/workspaces", json={"name": "Conflict Corp"})
    assert res_conflict.status_code == 409

    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_workspace_create_rate_limit_enforces_fail_closed_and_429():
    from fastapi import Request, Response
    from backend.core.dependencies.rate_limit import RateLimit

    dep = RateLimit(
        action="workspace_create",
        limit=5,
        window=3600,
        domain="api",
        key_type="global_user",
        degradation_policy="fail_closed",
    )

    user_ctx = get_mock_verified_user()
    fake_req = MagicMock(spec=Request)
    fake_req.state = MagicMock()
    fake_req.state.client_ip = "127.0.0.1"
    fake_req.state.user_context = user_ctx
    fake_res = Response()

    with patch("backend.cache.rate_limit.get_redis_client", side_effect=ConnectionError("Redis down")):
        with pytest.raises(Exception) as exc_info:
            await dep(fake_req, fake_res)
        assert getattr(exc_info.value, "status_code", None) == 429

    fake_redis = MagicMock()
    fake_redis.eval = AsyncMock(side_effect=[[1, 4, 0], [1, 3, 0], [0, 0, 120]])
    with patch("backend.cache.rate_limit.get_redis_client", return_value=fake_redis):
        # Request 1: tenant_id = None
        await dep(fake_req, fake_res)
        key_1 = fake_redis.eval.await_args_list[0].args[2]

        # Request 2: tenant_id switched to workspace-1
        user_ctx.tenant_id = str(uuid.uuid4())
        user_ctx.workspace_id = user_ctx.tenant_id
        await dep(fake_req, fake_res)
        key_2 = fake_redis.eval.await_args_list[1].args[2]

        assert key_1 == key_2
        assert key_1 == f"rg:v2:global:api:ratelimit_workspace_create_user:user_{user_ctx.id}"
        assert fake_res.headers["X-RateLimit-Limit"] == "5"
        assert fake_res.headers["X-RateLimit-Remaining"] == "3"

        # Request 3: tenant_id switched again, still hits the same bucket and returns 429 when exhausted
        user_ctx.tenant_id = str(uuid.uuid4())
        user_ctx.workspace_id = user_ctx.tenant_id
        with pytest.raises(Exception) as exc_info_2:
            await dep(fake_req, fake_res)
        assert getattr(exc_info_2.value, "status_code", None) == 429
        assert fake_redis.eval.await_args_list[2].args[2] == key_1


def test_auth_me_hydrates_display_name_and_username():
    from backend.core.dependencies.database import get_db

    user_ctx = get_mock_verified_user()
    mock_db = AsyncMock()
    mock_result = MagicMock()
    mock_result.first.return_value = ("Dr. Jane Creator", "jane.creator")
    mock_db.execute.return_value = mock_result

    app.dependency_overrides[get_current_user] = lambda: user_ctx
    app.dependency_overrides[get_db] = lambda: mock_db
    client = TestClient(app)

    res = client.get("/api/v1/auth/me")
    app.dependency_overrides.clear()

    assert res.status_code == 200
    data = res.json()["data"]
    assert data["display_name"] == "Dr. Jane Creator"
    assert data["username"] == "jane.creator"

