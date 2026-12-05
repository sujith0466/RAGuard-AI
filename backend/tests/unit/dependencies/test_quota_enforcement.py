from unittest.mock import AsyncMock, MagicMock, patch
import uuid
import pytest
from fastapi import HTTPException

from backend.core.auth.context import UserContext
from backend.core.dependencies.quota import enforce_workspace_quota
from backend.core.dependencies.workspace import get_workspace_member_or_raise
from backend.core.permissions.rbac import Role
from backend.models.entities.workspace_member import MemberStatus, WorkspaceMember


from backend.modules.analytics.services.quota import HierarchicalQuotaCheckResult


def _make_request(body: bytes = b"{}") -> MagicMock:
    req = MagicMock()
    req.body = AsyncMock(return_value=body)
    req.headers = {}
    return req


@pytest.mark.asyncio
async def test_quota_guard_under_limit_passes():
    ws_id = uuid.uuid4()
    user = UserContext(id=uuid.uuid4(), email="user@example.com", role=Role.ADMIN.value, workspace_id=ws_id)
    session = AsyncMock()

    guard = enforce_workspace_quota()

    with patch("backend.core.dependencies.quota.get_workspace_member_or_raise", new_callable=AsyncMock) as mock_auth, \
         patch("backend.core.dependencies.quota.QuotaGovernor") as mock_gov_cls:
        gov_instance = MagicMock()
        gov_instance.check_hierarchical_quota = AsyncMock(
            return_value=HierarchicalQuotaCheckResult(is_allowed=True)
        )
        mock_gov_cls.return_value = gov_instance

        # Should not raise
        await guard(request=_make_request(), workspace_id=ws_id, current_user=user, session=session)
        mock_auth.assert_called_once_with(ws_id, user, session)
        gov_instance.check_hierarchical_quota.assert_called_once()


@pytest.mark.asyncio
async def test_quota_guard_blocked_by_workspace_cap_raises_429():
    ws_id = uuid.uuid4()
    user = UserContext(id=uuid.uuid4(), email="user@example.com", role=Role.ADMIN.value, workspace_id=ws_id)
    session = AsyncMock()

    guard = enforce_workspace_quota()

    with patch("backend.core.dependencies.quota.get_workspace_member_or_raise", new_callable=AsyncMock), \
         patch("backend.core.dependencies.quota.QuotaGovernor") as mock_gov_cls:
        gov_instance = MagicMock()
        gov_instance.check_hierarchical_quota = AsyncMock(
            return_value=HierarchicalQuotaCheckResult(
                is_allowed=False,
                blocked_by="workspace_quota",
                detail="Workspace monthly token budget exceeded (10000/10000).",
            )
        )
        mock_gov_cls.return_value = gov_instance

        with pytest.raises(HTTPException) as exc_info:
            await guard(request=_make_request(), workspace_id=ws_id, current_user=user, session=session)

        assert exc_info.value.status_code == 429
        assert "Workspace monthly token budget exceeded" in exc_info.value.detail
        assert exc_info.value.headers.get("Retry-After") == "3600"


@pytest.mark.asyncio
async def test_quota_guard_blocked_by_user_cap_raises_429():
    ws_id = uuid.uuid4()
    user = UserContext(id=uuid.uuid4(), email="user@example.com", role=Role.MEMBER.value, workspace_id=ws_id)
    session = AsyncMock()

    guard = enforce_workspace_quota()

    with patch("backend.core.dependencies.quota.get_workspace_member_or_raise", new_callable=AsyncMock), \
         patch("backend.core.dependencies.quota.QuotaGovernor") as mock_gov_cls:
        gov_instance = MagicMock()
        gov_instance.check_hierarchical_quota = AsyncMock(
            return_value=HierarchicalQuotaCheckResult(
                is_allowed=False,
                blocked_by="user_quota",
                detail="User monthly token budget exceeded (500000/500000).",
            )
        )
        mock_gov_cls.return_value = gov_instance

        with pytest.raises(HTTPException) as exc_info:
            await guard(request=_make_request(), workspace_id=ws_id, current_user=user, session=session)

        assert exc_info.value.status_code == 429
        assert "User monthly token budget exceeded" in exc_info.value.detail
        assert exc_info.value.headers.get("Retry-After") == "3600"


@pytest.mark.asyncio
async def test_workspace_membership_authorization_active_member_passes():
    ws_id = uuid.uuid4()
    user_id = uuid.uuid4()
    user = UserContext(id=user_id, email="member@example.com", role=Role.MEMBER.value, workspace_id=ws_id)
    session = AsyncMock()

    with patch("backend.core.dependencies.workspace.WorkspaceMemberRepository") as mock_repo_cls:
        repo_instance = MagicMock()
        member = WorkspaceMember(id=uuid.uuid4(), workspace_id=ws_id, user_id=user_id, role="MEMBER", status=MemberStatus.ACTIVE.value)
        repo_instance.get_membership = AsyncMock(return_value=member)
        mock_repo_cls.return_value = repo_instance

        result = await get_workspace_member_or_raise(ws_id, user, session)
        assert result is not None
        assert result.workspace_id == ws_id


@pytest.mark.asyncio
async def test_workspace_membership_authorization_non_member_raises_403():
    ws_id = uuid.uuid4()
    user_id = uuid.uuid4()
    user = UserContext(id=user_id, email="intruder@example.com", role=Role.MEMBER.value, workspace_id=ws_id)
    session = AsyncMock()

    with patch("backend.core.dependencies.workspace.WorkspaceMemberRepository") as mock_repo_cls:
        repo_instance = MagicMock()
        repo_instance.get_membership = AsyncMock(return_value=None)
        mock_repo_cls.return_value = repo_instance

        with pytest.raises(HTTPException) as exc_info:
            await get_workspace_member_or_raise(ws_id, user, session)

        assert exc_info.value.status_code == 403
        assert "Forbidden" in exc_info.value.detail


@pytest.mark.asyncio
async def test_workspace_membership_authorization_platform_admin_bypasses():
    from types import SimpleNamespace

    ws_id = uuid.uuid4()
    user_id = uuid.uuid4()
    user = UserContext(id=user_id, email="admin@platform.com", role=Role.PLATFORM_ADMIN.value)
    session = AsyncMock()
    db_res = MagicMock()
    db_res.scalar_one_or_none.return_value = SimpleNamespace(
        id=user_id,
        is_active=True,
        is_deleted=False,
        role="platform_admin",
    )
    session.execute.return_value = db_res

    result = await get_workspace_member_or_raise(ws_id, user, session)
    assert result is None
