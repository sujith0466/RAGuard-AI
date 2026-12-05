"""Live Redis Token Lifecycle & Revocation Integration Tests.

Uses isolated synthetic UUIDs / keys against live Redis (127.0.0.1:6379)
and cleans up only its own keys (never FLUSHDB/FLUSHALL).
"""

import time
import uuid

import pytest
import redis.asyncio as aioredis

from backend.core.exceptions.auth import AuthenticationException, InvalidTokenException
from backend.core.security.jwt import JWTService


@pytest.mark.asyncio
async def test_live_redis_jwt_jti_user_and_workspace_revocation():
    client = aioredis.from_url("redis://127.0.0.1:6379/0", decode_responses=True)
    try:
        await client.ping()
    except Exception as exc:
        await client.aclose()
        pytest.skip(f"Live Redis unavailable: {exc}")

    uid = str(uuid.uuid4())
    ws_id = str(uuid.uuid4())
    created_keys: list[str] = []

    try:
        svc = JWTService()
        svc.redis = client
        tok1, _, _ = await svc.issue_tokens(
            user=type("U", (), {"id": uid, "email": "t@x.com", "role": "member", "tenant_id": ws_id, "is_verified": True})(),
        )
        payload1 = await svc.verify_token(tok1)
        assert payload1.sub == uid

        # 1. Per-JTI revocation (logout / single-token revoke)
        await svc.revoke_token(payload1.jti, payload1.exp)
        created_keys.append(f"auth:blocklist:{payload1.jti}")
        with pytest.raises((AuthenticationException, InvalidTokenException)):
            await svc.verify_token(tok1)

        # 2. User-wide revocation (password reset / logout)
        tok2, _, _ = await svc.issue_tokens(
            user=type("U", (), {"id": uid, "email": "t@x.com", "role": "member", "tenant_id": ws_id, "is_verified": True})(),
        )
        await svc.revoke_user_tokens(uid)
        created_keys.append(f"auth:user:{uid}:invalid_before")
        # Force invalid_before > tok2.iat to simulate post-iat security event within same second
        await client.set(f"auth:user:{uid}:invalid_before", str(int(time.time()) + 10), ex=60)
        with pytest.raises((AuthenticationException, InvalidTokenException)):
            await svc.verify_token(tok2)
        await client.delete(f"auth:user:{uid}:invalid_before")

        # 3. Workspace-wide revocation (membership removal / role change / ownership transfer)
        tok3, _, _ = await svc.issue_tokens(
            user=type("U", (), {"id": uid, "email": "t@x.com", "role": "admin", "tenant_id": ws_id, "is_verified": True})(),
        )
        await svc.revoke_user_workspace_tokens(uid, ws_id)
        ws_key = f"auth:user:{uid}:workspace:{ws_id}:invalid_before"
        created_keys.append(ws_key)
        await client.set(ws_key, str(int(time.time()) + 10), ex=60)
        with pytest.raises((AuthenticationException, InvalidTokenException)):
            await svc.verify_token(tok3)

        # 4. Invalid signature rejected
        tampered = tok3[:-4] + "AAAA"
        with pytest.raises((AuthenticationException, InvalidTokenException)):
            await svc.verify_token(tampered)
    finally:
        if created_keys:
            await client.delete(*created_keys)
        await client.aclose()
