"""Live PostgreSQL & Redis verification for /workspaces/new.

Requires an isolated test PostgreSQL database (raguard_test) and isolated Redis DB (15).
Cleans up only records created by this test module.
"""

import asyncio
import uuid
from unittest.mock import MagicMock, patch

import pytest
from fastapi import Request, Response
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from backend.api.v1.schemas.workspace_settings import get_default_workspace_settings
from backend.core.auth.context import UserContext
from backend.core.dependencies.rate_limit import RateLimit
from backend.core.permissions.rbac import Role
from backend.database.engine import get_session_factory
from backend.models.entities.audit_log import AuditLog
from backend.models.entities.user import User
from backend.models.entities.workspace import ProvisioningStatus, Workspace, WorkspaceStatus
from backend.models.entities.workspace_member import MemberStatus, WorkspaceMember, WorkspaceRole
from backend.models.entities.workspace_settings import WorkspaceSettings
from backend.repositories.workspace import WorkspaceRepository
from backend.repositories.workspace_member import WorkspaceMemberRepository
from backend.repositories.workspace_settings import WorkspaceSettingsRepository
from backend.services.workspace.provisioning_service import (
    WorkspaceProvisioningService,
    WorkspaceQuotaExceededError,
)
from backend.services.workspace.settings_service import compute_settings_hash


async def _create_test_user(session, prefix: str = "live_ws_test") -> User:
    uid = uuid.uuid4()
    user = User(
        id=uid,
        email=f"{prefix}_{uid.hex[:10]}@example.com",
        username=f"{prefix}_{uid.hex[:10]}",
        display_name="Live Test Owner",
        is_active=True,
        is_verified=True,
        is_deleted=False,
    )
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


async def _cleanup_user_and_workspaces(session, user_ids: list[uuid.UUID], workspace_ids: list[uuid.UUID]) -> None:
    if workspace_ids:
        await session.execute(delete(AuditLog).where(AuditLog.tenant_id.in_(workspace_ids)))
        await session.execute(delete(WorkspaceMember).where(WorkspaceMember.workspace_id.in_(workspace_ids)))
        await session.execute(delete(WorkspaceSettings).where(WorkspaceSettings.workspace_id.in_(workspace_ids)))
        await session.execute(delete(Workspace).where(Workspace.id.in_(workspace_ids)))
    if user_ids:
        await session.execute(delete(User).where(User.id.in_(user_ids)))
    await session.commit()


def _make_service(session) -> WorkspaceProvisioningService:
    return WorkspaceProvisioningService(
        workspace_repo=WorkspaceRepository(session),
        workspace_settings_repo=WorkspaceSettingsRepository(session),
        workspace_member_repo=WorkspaceMemberRepository(session),
    )


@pytest.mark.asyncio
async def test_live_pg_canonical_settings_soft_deleted_reservation_and_rollback():
    session_factory = get_session_factory()
    created_ws_ids: list[uuid.UUID] = []
    created_user_ids: list[uuid.UUID] = []

    async with session_factory() as session:
        user = await _create_test_user(session, "live_pg_a")
        owner_id = user.id
        created_user_ids.append(owner_id)

        try:
            service = _make_service(session)

            # 1. Canonical settings + hash initialization in PostgreSQL
            ws1 = await service.provision_workspace(
                session=session,
                name="Reserved Alpha",
                description="First workspace",
                owner_user_id=owner_id,
            )
            created_ws_ids.append(ws1.id)
            assert ws1.provisioning_status == ProvisioningStatus.READY.value

            settings_row = (
                await session.execute(select(WorkspaceSettings).where(WorkspaceSettings.workspace_id == ws1.id))
            ).scalar_one()
            expected_defaults = get_default_workspace_settings()
            assert settings_row.settings_json == expected_defaults
            assert settings_row.settings_hash == compute_settings_hash(expected_defaults)
            assert settings_row.version == 1
            assert settings_row.schema_version == 1

            # 2. Soft-deleted slug & public_id remain permanently reserved
            ws1.is_deleted = True
            ws1.status = WorkspaceStatus.DELETED.value
            await session.commit()

            ws2 = await service.provision_workspace(
                session=session,
                name="Reserved Alpha",
                description="Second workspace after soft delete",
                owner_user_id=owner_id,
            )
            created_ws_ids.append(ws2.id)
            assert ws2.slug != ws1.slug
            assert ws2.slug.startswith("reserved-alpha-")
            assert ws2.public_id != ws1.public_id

            # 3. Atomic rollback on mid-transaction failure leaves zero partial rows
            before_count = len((await session.execute(select(Workspace.id))).scalars().all())
            orig_flush = session.flush

            async def _fail_on_second_flush(*args, **kwargs):
                # Fail after objects are added to simulate mid-transaction DB failure
                raise RuntimeError("Simulated mid-transaction failure")

            with patch.object(session, "flush", side_effect=_fail_on_second_flush):
                with pytest.raises(RuntimeError, match="Simulated mid-transaction failure"):
                    await service.provision_workspace(
                        session=session,
                        name="Rollback Gamma",
                        owner_user_id=owner_id,
                    )
            await session.rollback()
            after_count = len((await session.execute(select(Workspace.id))).scalars().all())
            assert after_count == before_count

            # 4. IntegrityError recovery via rollback + retry
            real_flush = orig_flush
            call_counter = {"n": 0}

            async def _integrity_once(*args, **kwargs):
                call_counter["n"] += 1
                if call_counter["n"] == 1:
                    raise IntegrityError("INSERT", {}, Exception("simulated unique race"))
                return await real_flush(*args, **kwargs)

            with patch.object(session, "flush", side_effect=_integrity_once):
                ws3 = await service.provision_workspace(
                    session=session,
                    name="Integrity Recovery Corp",
                    owner_user_id=owner_id,
                )
            created_ws_ids.append(ws3.id)
            assert ws3.provisioning_status == ProvisioningStatus.READY.value
        finally:
            await session.rollback()
            await _cleanup_user_and_workspaces(session, created_user_ids, created_ws_ids)


@pytest.mark.asyncio
async def test_live_pg_concurrent_ownership_quota_enforcement():
    session_factory = get_session_factory()
    created_ws_ids: list[uuid.UUID] = []
    created_user_ids: list[uuid.UUID] = []

    async with session_factory() as setup_session:
        owner = await _create_test_user(setup_session, "live_quota_owner")
        other_owner = await _create_test_user(setup_session, "live_quota_other")
        created_user_ids.extend([owner.id, other_owner.id])

        try:
            service = _make_service(setup_session)

            # Create 4 active owned workspaces
            for idx in range(4):
                ws = await service.provision_workspace(
                    session=setup_session,
                    name=f"Quota Active {idx}",
                    owner_user_id=owner.id,
                )
                created_ws_ids.append(ws.id)

            # Create 1 soft-deleted owned workspace (must NOT count toward quota)
            ws_deleted = await service.provision_workspace(
                session=setup_session,
                name="Quota Soft Deleted",
                owner_user_id=owner.id,
            )
            created_ws_ids.append(ws_deleted.id)
            ws_deleted.is_deleted = True
            ws_deleted.status = WorkspaceStatus.DELETED.value
            await setup_session.commit()

            # Create 1 workspace owned by another user where `owner` is only a MEMBER (must NOT count)
            ws_other = await service.provision_workspace(
                session=setup_session,
                name="Other Owner Org",
                owner_user_id=other_owner.id,
            )
            created_ws_ids.append(ws_other.id)
            setup_session.add(
                WorkspaceMember(
                    workspace_id=ws_other.id,
                    user_id=owner.id,
                    role=WorkspaceRole.MEMBER.value,
                    status=MemberStatus.ACTIVE.value,
                    is_deleted=False,
                )
            )
            await setup_session.commit()

            member_repo = WorkspaceMemberRepository(setup_session)
            assert await member_repo.count_user_owned_workspaces(owner.id) == 4

            # Launch 2 simultaneous creation attempts at boundary 4 -> 5 using separate DB sessions
            async def _attempt_create(idx: int):
                async with session_factory() as s:
                    svc = _make_service(s)
                    return await svc.provision_workspace(
                        session=s,
                        name=f"Concurrent Boundary {idx}",
                        owner_user_id=owner.id,
                    )

            results = await asyncio.gather(_attempt_create(1), _attempt_create(2), return_exceptions=True)
            successes = [r for r in results if isinstance(r, Workspace)]
            quota_errors = [r for r in results if isinstance(r, WorkspaceQuotaExceededError)]

            for s_ws in successes:
                created_ws_ids.append(s_ws.id)

            assert len(successes) == 1
            assert len(quota_errors) == 1
            assert await member_repo.count_user_owned_workspaces(owner.id) == 5
        finally:
            await setup_session.rollback()
            await _cleanup_user_and_workspaces(setup_session, created_user_ids, created_ws_ids)


@pytest.mark.asyncio
async def test_live_redis_rate_limiting_and_fail_closed_behavior():
    dep_create = RateLimit(
        action="workspace_create",
        limit=5,
        window=3600,
        domain="api",
        key_type="global_user",
        degradation_policy="fail_closed",
    )
    dep_other = RateLimit(
        action="other_action",
        limit=2,
        window=3600,
        domain="api",
        key_type="user",
        degradation_policy="fail_open",
    )

    user1_id = uuid.uuid4()
    user2_id = uuid.uuid4()

    def _make_req(uid: uuid.UUID, tid: str | None) -> Request:
        req = MagicMock(spec=Request)
        req.state = MagicMock()
        req.state.client_ip = "127.0.0.1"
        req.state.user_context = UserContext(
            id=uid,
            email=f"{uid.hex[:8]}@example.com",
            role=Role.VIEWER,
            is_active=True,
            is_verified=True,
            tenant_id=tid,
        )
        return req

    # 1. Real Redis Lua sliding window: 5 allowed across tenant switches
    for i in range(5):
        res = Response()
        tid = None if i == 0 else str(uuid.uuid4())
        await dep_create(_make_req(user1_id, tid), res)
        assert res.headers["X-RateLimit-Limit"] == "5"
        assert res.headers["X-RateLimit-Remaining"] == str(4 - i)

    # 2. 6th request rejected with HTTP 429 even after switching tenant_id
    with pytest.raises(Exception) as exc_429:
        await dep_create(_make_req(user1_id, str(uuid.uuid4())), Response())
    assert getattr(exc_429.value, "status_code", None) == 429

    # 3. Independent user2 has its own fresh bucket
    res_u2 = Response()
    await dep_create(_make_req(user2_id, None), res_u2)
    assert res_u2.headers["X-RateLimit-Remaining"] == "4"

    # 4. Unrelated endpoint with key_type="user" remains tenant-scoped & unaffected
    res_other = Response()
    await dep_other(_make_req(user1_id, str(uuid.uuid4())), res_other)
    assert res_other.headers["X-RateLimit-Remaining"] == "1"

    # 5. Simulated Redis outage triggers fail-closed HTTP 429; restoring client resumes normal behavior
    import redis.asyncio as aioredis

    dead_client = aioredis.Redis.from_url("redis://127.0.0.1:6399/15", socket_timeout=0.2)
    try:
        with patch("backend.cache.rate_limit.get_redis_client", return_value=dead_client):
            with pytest.raises(Exception) as exc_outage:
                await dep_create(_make_req(user2_id, None), Response())
            assert getattr(exc_outage.value, "status_code", None) == 429
    finally:
        await dead_client.aclose()

    res_u2_restored = Response()
    await dep_create(_make_req(user2_id, None), res_u2_restored)
    assert res_u2_restored.headers["X-RateLimit-Remaining"] == "3"
