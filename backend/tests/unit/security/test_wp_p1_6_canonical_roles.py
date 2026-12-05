"""WP-P1-6: Canonical Role Governance (OWNER, ADMIN, MEMBER Only; Zero VIEWER) Tests."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from fastapi import HTTPException
import pytest
from pydantic import ValidationError

from backend.api.v1.routes.auth import demo_switch_role
from backend.api.v1.schemas.auth import DemoRoleSwitchRequest
from backend.api.v1.schemas.workspace_onboarding import (
    JoinCodeSettingsSchema,
    WorkspacePreviewData,
)
from backend.core.auth.context import TokenPayload, UserContext
from backend.core.permissions.guards import ROLE_HIERARCHY, evaluate_role_access
from backend.core.permissions.rbac import WORKSPACE_ROLES, Role
from backend.core.permissions.registry import get_permission_registry
from backend.models.entities.user import User
from backend.models.entities.workspace_member import WorkspaceRole


def test_role_enum_and_hierarchy_have_no_viewer():
    assert not hasattr(Role, "VIEWER")
    assert WORKSPACE_ROLES == (Role.OWNER, Role.ADMIN, Role.MEMBER)
    assert Role.is_workspace_role("OWNER") is True
    assert Role.is_workspace_role("ADMIN") is True
    assert Role.is_workspace_role("MEMBER") is True
    assert Role.is_workspace_role("VIEWER") is False
    assert all(r.value != "viewer" for r in ROLE_HIERARCHY)

    with pytest.raises(ValueError):
        Role.from_str("viewer")
    with pytest.raises(ValueError):
        Role.from_str(None)
    with pytest.raises(ValueError):
        Role.from_str("unknown_role")

    assert evaluate_role_access("viewer", (Role.MEMBER,)) is False
    assert evaluate_role_access("unknown", (Role.MEMBER,)) is False


def test_workspace_role_rejects_viewer_strictly():
    assert not hasattr(WorkspaceRole, "VIEWER")
    assert WorkspaceRole.is_valid("OWNER") is True
    assert WorkspaceRole.is_valid("ADMIN") is True
    assert WorkspaceRole.is_valid("MEMBER") is True
    assert WorkspaceRole.is_valid("VIEWER") is False

    with pytest.raises(ValueError):
        WorkspaceRole.from_str("VIEWER")
    with pytest.raises(ValueError):
        WorkspaceRole.from_str(None)


def test_models_and_context_defaults_are_never_viewer():
    assert User.role.default.arg == "member"
    tp = TokenPayload(sub="u1", exp=9999999999)
    assert tp.role == "member"
    ctx = UserContext(id=uuid.uuid4(), email="u@acme.com")
    assert ctx.role == Role.MEMBER


def test_onboarding_schemas_reject_viewer():
    with pytest.raises(ValidationError):
        WorkspacePreviewData(
            workspace_id="WS-1234",
            workspace_name="Acme",
            workspace_slug="acme",
            default_join_role="VIEWER",
        )

    with pytest.raises(ValidationError):
        JoinCodeSettingsSchema(
            enabled=True,
            default_role="VIEWER",
            require_approval=False,
        )


@pytest.mark.asyncio
async def test_demo_switch_role_rejects_viewer():
    demo_uid = uuid.uuid4()
    ctx = UserContext(
        id=demo_uid,
        email="demo@raguard.ai",
        role=Role.MEMBER,
        demo_role_switcher_enabled=True,
    )
    req = MagicMock()
    req.state = SimpleNamespace(token_payload=None)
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
                payload=DemoRoleSwitchRequest(target_role="viewer"),
                current_user=ctx,
                db=AsyncMock(),
            )
    assert exc_info.value.status_code == 422


def test_canonical_roles_migration_head():
    import importlib.util
    from pathlib import Path

    path = Path("backend/database/migrations/versions/20261204_p1_6_canonical_roles.py")
    spec = importlib.util.spec_from_file_location("p1_6_roles", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert len(mod.revision) <= 32
    assert mod.down_revision == "20261204_p0_3_worm_compat"
