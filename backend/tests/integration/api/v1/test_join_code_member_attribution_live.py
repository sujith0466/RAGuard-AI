"""Live PostgreSQL integration tests for Change 2: Member-Side Corresponding Admin/Owner Join Code.

Verifies per-Admin/Owner join code isolation, member attribution on join,
cross-admin isolation, regeneration synchronization, and tenant isolation
using isolated test database raguard_test.
"""

import uuid

import pytest
from sqlalchemy import delete, select

from backend.api.v1.schemas.workspace_join_code import MemberAccessStatusEnum
from backend.api.v1.schemas.workspace_onboarding import JoinWorkspaceRequest
from backend.database.engine import get_session_factory
from backend.models.entities.audit_log import AuditLog
from backend.models.entities.user import User
from backend.models.entities.workspace import ProvisioningStatus, Workspace, WorkspaceStatus
from backend.models.entities.workspace_join_code import (
    WorkspaceJoinCode,
    WorkspaceJoinCodeRedemption,
)
from backend.models.entities.workspace_member import MemberStatus, WorkspaceMember, WorkspaceRole
from backend.models.entities.workspace_settings import WorkspaceSettings
from backend.repositories.workspace import WorkspaceRepository
from backend.repositories.workspace_join_code import WorkspaceJoinCodeRepository
from backend.repositories.workspace_member import WorkspaceMemberRepository
from backend.repositories.workspace_settings import WorkspaceSettingsRepository
from backend.services.workspace.join_code_service import JoinCodeService
from backend.services.workspace.management_service import WorkspaceUnauthorizedError
from backend.services.workspace.workspace_joining_service import (
    WorkspaceJoinCodeInvalidError,
    WorkspaceJoiningService,
)


async def _mk_user(session, prefix: str, display_name: str) -> User:
    uid = uuid.uuid4()
    u = User(
        id=uid,
        email=f"{prefix}_{uid.hex[:8]}@example.com",
        username=f"{prefix}_{uid.hex[:8]}",
        display_name=display_name,
        is_active=True,
        is_verified=True,
        is_deleted=False,
    )
    session.add(u)
    await session.flush()
    return u


def _make_join_code_service(session) -> JoinCodeService:
    return JoinCodeService(
        settings_repo=WorkspaceSettingsRepository(session),
        member_repo=WorkspaceMemberRepository(session),
        workspace_repo=WorkspaceRepository(session),
        join_code_repo=WorkspaceJoinCodeRepository(session),
    )


def _make_joining_service(session) -> WorkspaceJoiningService:
    from unittest.mock import MagicMock

    return WorkspaceJoiningService(
        workspace_repo=WorkspaceRepository(session),
        member_repo=WorkspaceMemberRepository(session),
        settings_repo=WorkspaceSettingsRepository(session),
        join_code_service=_make_join_code_service(session),
        invitation_service=MagicMock(),
    )


@pytest.mark.asyncio
async def test_live_pg_multi_admin_member_join_code_isolation_and_regeneration():
    session_factory = get_session_factory()
    user_ids: list[uuid.UUID] = []
    ws_ids: list[uuid.UUID] = []

    async with session_factory() as session:
        # raguard_test lacks workspace_settings_history table; skip only that audit history insert in test setup
        from backend.models.entities.workspace_settings_history import WorkspaceSettingsHistory

        orig_add = session.add

        def _filtered_add(obj, *args, **kwargs):
            if isinstance(obj, WorkspaceSettingsHistory):
                return None
            return orig_add(obj, *args, **kwargs)

        session.add = _filtered_add
        try:
            admin_a = await _mk_user(session, "admin_a", "Admin Alpha")
            admin_b = await _mk_user(session, "admin_b", "Admin Beta")
            m_a1 = await _mk_user(session, "mem_a1", "Member A1")
            m_a2 = await _mk_user(session, "mem_a2", "Member A2")
            m_a3 = await _mk_user(session, "mem_a3", "Member A3")
            m_d = await _mk_user(session, "mem_d", "Member D")
            m_e = await _mk_user(session, "mem_e", "Member E")
            outsider = await _mk_user(session, "outsider", "Outsider User")
            user_ids.extend([admin_a.id, admin_b.id, m_a1.id, m_a2.id, m_a3.id, m_d.id, m_e.id, outsider.id])

            ws_id = uuid.uuid4()
            ws_ids.append(ws_id)
            ws = Workspace(
                id=ws_id,
                name="Multi Admin Org",
                slug=f"multi-admin-{ws_id.hex[:8]}",
                public_id=f"MULTI-{ws_id.hex[:6].upper()}",
                status=WorkspaceStatus.ACTIVE.value,
                provisioning_status=ProvisioningStatus.READY.value,
                storage_prefix=f"workspace/{ws_id}/",
                qdrant_namespace=f"workspace_{ws_id.hex}",
            )
            session.add(ws)
            session.add(
                WorkspaceSettings(
                    workspace_id=ws_id,
                    settings_json={"join_code": {"is_enabled": True, "default_role": "MEMBER"}},
                    schema_version=1,
                    version=1,
                    settings_hash="init",
                )
            )
            session.add(
                WorkspaceMember(
                    workspace_id=ws_id,
                    user_id=admin_a.id,
                    role=WorkspaceRole.OWNER.value,
                    status=MemberStatus.ACTIVE.value,
                    is_deleted=False,
                )
            )
            session.add(
                WorkspaceMember(
                    workspace_id=ws_id,
                    user_id=admin_b.id,
                    role=WorkspaceRole.ADMIN.value,
                    status=MemberStatus.ACTIVE.value,
                    is_deleted=False,
                )
            )
            await session.commit()

            jc_svc = _make_join_code_service(session)
            joining_svc = _make_joining_service(session)

            # 1. Admin A and Admin B generate independent active join codes
            gen_a1 = await jc_svc.generate_new_join_code(session, ws_id, admin_a.id, expires_in_days=7)
            gen_b1 = await jc_svc.generate_new_join_code(session, ws_id, admin_b.id, expires_in_days=7)
            code_a1 = gen_a1.join_code
            code_b1 = gen_b1.join_code
            assert code_a1 != code_b1

            # 2. Members A1/A2/A3 join with Admin A's code; Members D/E join with Admin B's code
            for m in (m_a1, m_a2, m_a3):
                await joining_svc.join_workspace(
                    session,
                    m.id,
                    user_email=m.email,
                    workspace_identifier=ws.public_id,
                    join_code=code_a1,
                )
            for m in (m_d, m_e):
                await joining_svc.join_workspace(
                    session,
                    m.id,
                    user_email=m.email,
                    workspace_identifier=ws.public_id,
                    join_code=code_b1,
                )

            # Verify DB attribution for both groups
            for m in (m_a1, m_a2, m_a3):
                mem_row = await WorkspaceMemberRepository(session).get_membership(ws_id, m.id)
                assert mem_row is not None
                assert mem_row.invited_by_user_id == admin_a.id
                assert mem_row.member_metadata["attribution_snapshot"]["creator_user_id"] == str(admin_a.id)
                assert mem_row.role == WorkspaceRole.MEMBER.value

            for m in (m_d, m_e):
                mem_row = await WorkspaceMemberRepository(session).get_membership(ws_id, m.id)
                assert mem_row is not None
                assert mem_row.invited_by_user_id == admin_b.id
                assert mem_row.member_metadata["attribution_snapshot"]["creator_user_id"] == str(admin_b.id)

            # 3. Verify each group sees ONLY their corresponding Admin/Owner's code
            for m in (m_a1, m_a2, m_a3):
                res = await jc_svc.resolve_member_join_credentials(session, ws_id, m.id)
                assert res.status == MemberAccessStatusEnum.ACTIVE
                assert res.join_code == code_a1
                assert res.creator_name == "Admin Alpha"
                assert res.join_code != code_b1

            for m in (m_d, m_e):
                res = await jc_svc.resolve_member_join_credentials(session, ws_id, m.id)
                assert res.status == MemberAccessStatusEnum.ACTIVE
                assert res.join_code == code_b1
                assert res.creator_name == "Admin Beta"
                assert res.join_code != code_a1

            # 4. Cross-tenant / non-member denied
            with pytest.raises(WorkspaceUnauthorizedError):
                await jc_svc.resolve_member_join_credentials(session, ws_id, outsider.id)

            # 5. Admin A regenerates -> old code_a1 rejected; Admin A & A1/A2/A3 see code_a2; Admin B & D/E unaffected
            gen_a2 = await jc_svc.generate_new_join_code(
                session, ws_id, admin_a.id, expires_in_days=7, is_regeneration=True
            )
            code_a2 = gen_a2.join_code
            assert code_a2 != code_a1

            with pytest.raises(WorkspaceJoinCodeInvalidError):
                await joining_svc.join_workspace(
                    session,
                    outsider.id,
                    user_email=outsider.email,
                    workspace_identifier=ws.public_id,
                    join_code=code_a1,
                )

            _, creator_a_code = await jc_svc.get_creator_join_code(session, ws_id, admin_a.id)
            assert creator_a_code == code_a2
            for m in (m_a1, m_a2, m_a3):
                res = await jc_svc.resolve_member_join_credentials(session, ws_id, m.id)
                assert res.join_code == code_a2

            for m in (m_d, m_e):
                res = await jc_svc.resolve_member_join_credentials(session, ws_id, m.id)
                assert res.join_code == code_b1

            # 6. Admin B regenerates -> old code_b1 rejected; Admin B & D/E see code_b2; Admin A & A1/A2/A3 unaffected
            gen_b2 = await jc_svc.generate_new_join_code(
                session, ws_id, admin_b.id, expires_in_days=7, is_regeneration=True
            )
            code_b2 = gen_b2.join_code
            assert code_b2 != code_b1

            with pytest.raises(WorkspaceJoinCodeInvalidError):
                await joining_svc.join_workspace(
                    session,
                    outsider.id,
                    user_email=outsider.email,
                    workspace_identifier=ws.public_id,
                    join_code=code_b1,
                )

            _, creator_b_code = await jc_svc.get_creator_join_code(session, ws_id, admin_b.id)
            assert creator_b_code == code_b2
            for m in (m_d, m_e):
                res = await jc_svc.resolve_member_join_credentials(session, ws_id, m.id)
                assert res.join_code == code_b2

            for m in (m_a1, m_a2, m_a3):
                res = await jc_svc.resolve_member_join_credentials(session, ws_id, m.id)
                assert res.join_code == code_a2
        finally:
            await session.rollback()
            if ws_ids:
                await session.execute(delete(WorkspaceJoinCodeRedemption).where(WorkspaceJoinCodeRedemption.workspace_id.in_(ws_ids)))
                await session.execute(delete(WorkspaceJoinCode).where(WorkspaceJoinCode.workspace_id.in_(ws_ids)))
                await session.execute(delete(AuditLog).where(AuditLog.tenant_id.in_(ws_ids)))
                await session.execute(delete(WorkspaceMember).where(WorkspaceMember.workspace_id.in_(ws_ids)))
                await session.execute(delete(WorkspaceSettings).where(WorkspaceSettings.workspace_id.in_(ws_ids)))
                await session.execute(delete(Workspace).where(Workspace.id.in_(ws_ids)))
            if user_ids:
                await session.execute(delete(User).where(User.id.in_(user_ids)))
            await session.commit()
