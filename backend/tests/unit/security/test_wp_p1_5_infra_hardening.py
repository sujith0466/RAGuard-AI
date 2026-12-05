"""Unit tests for WP-P1-5 Infrastructure, Middleware, and Service Hardening."""

from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from fastapi import HTTPException, UploadFile
import pytest
from starlette.datastructures import Headers

from backend.api.v1.routes.users import upload_avatar
from backend.core.auth.context import UserContext
from backend.core.middleware.admission_control import AdmissionControlMiddleware
from backend.core.middleware.provisioning_guard import WorkspaceProvisioningGuardMiddleware
from backend.core.permissions.rbac import Role
from backend.core.security.webhook_crypto import WebhookCryptoError
from backend.modules.vector.services.vector_service import VectorStorageService
from backend.services.workspace_webhooks import WorkspaceWebhookService


@pytest.mark.asyncio
async def test_webhook_get_delivery_secret_fails_closed_on_crypto_error():
    db = AsyncMock()
    svc = WorkspaceWebhookService(db)
    webhook = SimpleNamespace(
        id=uuid.uuid4(),
        encrypted_secret="corrupted-ciphertext",
        secret_hash="legacy-plaintext-should-not-be-used",
    )
    with patch(
        "backend.services.workspace_webhooks.decrypt_webhook_secret",
        side_effect=WebhookCryptoError("bad key"),
    ):
        with pytest.raises(WebhookCryptoError):
            await svc.get_delivery_secret(webhook)


@pytest.mark.asyncio
async def test_admission_control_awaits_get_redis_client_and_fails_closed_when_none():
    mw = AdmissionControlMiddleware(app=MagicMock())
    with patch(
        "backend.core.middleware.admission_control.get_redis_client",
        new=AsyncMock(return_value=None),
    ):
        admit = await mw._admit_writer("tok-1")
    assert admit == -1


@pytest.mark.asyncio
async def test_provisioning_guard_ignores_unauthenticated_workspace_header():
    mw = WorkspaceProvisioningGuardMiddleware(app=MagicMock())
    called = False

    async def fake_call_next(_req):
        nonlocal called
        called = True
        return MagicMock(status_code=200)

    req = SimpleNamespace(
        url=SimpleNamespace(path="/api/v1/documents/upload"),
        method="POST",
        state=SimpleNamespace(),
        headers={"X-Workspace-ID": str(uuid.uuid4())},
        query_params={},
        app=SimpleNamespace(state=SimpleNamespace()),
    )
    res = await mw.dispatch(req, fake_call_next)
    assert called is True
    assert res.status_code == 200


@pytest.mark.asyncio
async def test_vector_service_rejects_cross_tenant_collection():
    svc = VectorStorageService(session=AsyncMock(), provider=MagicMock(), dispatcher=MagicMock())
    with pytest.raises(ValueError, match="Cross-tenant collection access denied"):
        await svc.delete_document_points(
            document_id=uuid.uuid4(),
            tenant_id=str(uuid.uuid4()),
            collection_name="other_tenant_collection",
        )


@pytest.mark.asyncio
async def test_upload_avatar_rejects_spoofed_magic_bytes_and_filename():
    db = AsyncMock()
    res = MagicMock()
    res.scalar_one_or_none.return_value = SimpleNamespace(
        id=uuid.uuid4(),
        email="u@x.com",
        username="u",
        avatar_url=None,
        role="member",
        is_active=True,
        profile_data={},
        preferences={},
        workspace_settings={},
    )
    db.execute.return_value = res

    spoofed = UploadFile(
        file=BytesIO(b"<svg onload=alert(1)>"),
        filename="evil.html",
        headers=Headers({"content-type": "image/png"}),
    )
    ctx = UserContext(id=uuid.uuid4(), email="u@x.com", role=Role.MEMBER)
    with pytest.raises(HTTPException) as exc_info:
        await upload_avatar(file=spoofed, current_user=ctx, db=db, storage=AsyncMock())
    assert exc_info.value.status_code == 400


def test_p1_5_migration_chains_from_p1_6():
    import importlib.util
    from pathlib import Path

    path = Path("backend/database/migrations/versions/20261204_p1_5_infra_hardening.py")
    spec = importlib.util.spec_from_file_location("p1_5_infra", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert len(mod.revision) <= 32
    assert mod.down_revision == "20261204_p1_6_canonical_roles"


@pytest.mark.asyncio
async def test_get_collection_status_rejects_cross_tenant_collection():
    svc = VectorStorageService(session=AsyncMock(), provider=AsyncMock(), dispatcher=MagicMock())
    with pytest.raises(ValueError, match="Cross-tenant collection access denied"):
        await svc.get_collection_status("other_tenant_collection", tenant_id=str(uuid.uuid4()))


def test_notifications_ws_has_no_query_token_param():
    import inspect
    from backend.api.v1.routes.notifications import websocket_notifications

    sig = inspect.signature(websocket_notifications)
    assert "token" not in sig.parameters
