"""WP-P1-1: Token Lifecycle, Event Wiring, Fail-Closed Redis & Cookie Security Tests."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest
from fastapi import HTTPException

from backend.core.auth.context import UserContext
from backend.core.config.security import SecuritySettings, get_default_cors
from backend.core.dependencies.database import get_workspace_membership_service
from backend.core.exceptions.auth import AuthenticationException, InvalidTokenException
from backend.core.permissions.rbac import Role
from backend.core.security.jwt import JWTService
from backend.services.auth.auth_service import AuthService


@pytest.mark.asyncio
async def test_membership_service_di_wires_event_dispatcher():
    dispatcher = MagicMock()
    svc = await get_workspace_membership_service(
        member_repo=MagicMock(),
        workspace_repo=MagicMock(),
        event_dispatcher=dispatcher,
    )
    assert svc.event_dispatcher is dispatcher


@pytest.mark.asyncio
async def test_jwt_verify_fails_closed_when_redis_missing_in_prod(monkeypatch):
    monkeypatch.setenv("APP_ENVIRONMENT", "production")
    svc = JWTService(
        hmac_secret_key="a_very_secure_32_byte_test_secret_key!",
        signing_algorithm="HS256",
        allowed_algorithms=["HS256"],
    )
    svc.redis = None
    user = SimpleNamespace(id=uuid.uuid4(), email="u@acme.com", role="member", tenant_id=None)
    token, _, _ = await svc.issue_tokens(user=user)

    with pytest.raises(AuthenticationException, match="revocation store unavailable"):
        await svc.verify_token(token)


@pytest.mark.asyncio
async def test_jwt_verify_checks_workspace_invalid_before_for_tenant_id_claim(monkeypatch):
    monkeypatch.setenv("APP_ENVIRONMENT", "testing")
    svc = JWTService(
        hmac_secret_key="a_very_secure_32_byte_test_secret_key!",
        signing_algorithm="HS256",
        allowed_algorithms=["HS256"],
    )
    ws_id = str(uuid.uuid4())
    uid = str(uuid.uuid4())

    fake_redis = AsyncMock()
    fake_redis.get.side_effect = lambda key: (
        None if "blocklist" in key or f"auth:user:{uid}:invalid_before" == key
        else "9999999999" if f"workspace:{ws_id}:invalid_before" in key
        else None
    )
    svc.redis = fake_redis

    import jwt as pyjwt
    import time

    now = int(time.time())
    token = pyjwt.encode(
        {
            "sub": uid,
            "iss": svc.issuer,
            "aud": svc.audience,
            "exp": now + 900,
            "nbf": now,
            "iat": now,
            "jti": str(uuid.uuid4()),
            "tenant_id": ws_id,
            "role": "member",
        },
        svc.hmac_secret_key,
        algorithm="HS256",
    )

    with pytest.raises(InvalidTokenException, match="workspace permission changes"):
        await svc.verify_token(token)


@pytest.mark.asyncio
async def test_logout_revokes_all_user_access_tokens():
    session = AsyncMock()
    jwt_service = AsyncMock()
    auth_svc = AuthService(session=session)
    auth_svc.jwt_service = jwt_service
    uid = uuid.uuid4()

    await auth_svc.logout(jti="jti-1", exp=9999999999, user_id=uid)

    jwt_service.revoke_token.assert_awaited_once_with("jti-1", 9999999999)
    jwt_service.revoke_user_tokens.assert_awaited_once_with(str(uid))
    session.commit.assert_awaited_once()


def test_cookie_secure_and_cors_respect_app_environment(monkeypatch):
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.setenv("APP_ENVIRONMENT", "production")
    monkeypatch.setenv("FRONTEND_URL", "https://app.veritasrag.io")

    sec = SecuritySettings()
    assert sec.cookie_secure is True
    assert get_default_cors() == "https://app.veritasrag.io"


@pytest.mark.asyncio
async def test_demo_switch_role_rejects_arbitrary_workspace_without_membership():
    from backend.api.v1.routes.auth import demo_switch_role
    from backend.api.v1.schemas.auth import DemoRoleSwitchRequest

    demo_uid = uuid.uuid4()
    own_ws = uuid.uuid4()
    victim_ws = uuid.uuid4()

    current_user = UserContext(
        id=demo_uid,
        email="demo@raguard.ai",
        role=Role.MEMBER,
        tenant_id=str(own_ws),
        demo_role_switcher_enabled=True,
    )
    req = MagicMock()
    req.state = SimpleNamespace(token_payload=None)

    db = AsyncMock()
    mem_res = MagicMock()
    mem_res.scalar_one_or_none.return_value = None
    db.execute.return_value = mem_res

    fake_settings = SimpleNamespace(
        features=SimpleNamespace(
            demo_role_switcher_enabled=True,
            demo_account_user_id=str(demo_uid),
            demo_allow_platform_admin_simulation=False,
        )
    )

    with patch("backend.api.v1.routes.auth.get_settings", return_value=fake_settings):
        with pytest.raises(HTTPException) as exc_info:
            await demo_switch_role(
                request=req,
                payload=DemoRoleSwitchRequest(target_role="owner", workspace_id=str(victim_ws)),
                current_user=current_user,
                db=db,
            )
    assert exc_info.value.status_code == 403
    assert "membership" in exc_info.value.detail.lower() or "workspace" in exc_info.value.detail.lower()
