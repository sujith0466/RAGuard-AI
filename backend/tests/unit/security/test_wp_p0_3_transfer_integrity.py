"""WP-P0-3: Ownership Transfer Commit, LEAVE Precondition & WORM Migration Unit Tests."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest

from backend.models.entities.workspace import Workspace, WorkspaceStatus
from backend.models.entities.workspace_member import MemberStatus, WorkspaceMember
from backend.models.entities.workspace_ownership_transfer import (
    DecisionStatus,
    FormerOwnerChoice,
    TransferStatus,
    WorkspaceOwnershipTransfer,
)
from backend.services.workspace_transfer_service import WorkspaceTransferService


def _make_session_with_sequence(results: list):
    session = AsyncMock()
    session.add = MagicMock()
    session.commit = AsyncMock()
    session.flush = AsyncMock()
    session.refresh = AsyncMock()
    exec_mocks = []
    for item in results:
        m = MagicMock()
        m.scalar_one_or_none.return_value = item
        m.scalar_one.return_value = item
        exec_mocks.append(m)
    session.execute.side_effect = exec_mocks
    return session


@pytest.mark.asyncio
async def test_record_former_owner_choice_leave_sets_decided_by_and_commits():
    ws_id = uuid.uuid4()
    transfer_id = uuid.uuid4()
    former_owner_id = uuid.uuid4()
    nominee_id = uuid.uuid4()
    now = datetime.now(UTC)

    ws = Workspace(id=ws_id, name="Acme", slug="acme", status=WorkspaceStatus.ACTIVE.value)
    transfer = WorkspaceOwnershipTransfer(
        id=transfer_id,
        workspace_id=ws_id,
        nominated_by_user_id=former_owner_id,
        nominee_user_id=nominee_id,
        status=TransferStatus.ACCEPTED.value,
        former_owner_choice=FormerOwnerChoice.PENDING.value,
        decision_status=DecisionStatus.PENDING.value,
        decision_deadline_at=now + timedelta(days=20),
    )
    former_member = WorkspaceMember(
        workspace_id=ws_id,
        user_id=former_owner_id,
        role="MEMBER",
        status=MemberStatus.TRANSFER_PENDING.value,
        is_deleted=False,
    )

    # execute sequence: DB NOW(), Workspace, Transfer, FormerMember, Reminder update
    session = _make_session_with_sequence([ws, transfer, now, former_member, None, None, None])
    service = WorkspaceTransferService()

    with patch("backend.services.workspace_transfer_service.FormerOwnerDepartureService.record_departure", new_callable=AsyncMock):
        res = await service.record_former_owner_choice(
            session=session,
            workspace_id=ws_id,
            transfer_id=transfer_id,
            current_user_id=former_owner_id,
            choice="LEAVE",
            notes="Handing off cleanly",
        )

    assert res.former_owner_choice == FormerOwnerChoice.LEAVE.value
    assert res.decided_by_user_id == former_owner_id
    assert res.response_notes == "Handing off cleanly"
    session.commit.assert_awaited_once()
    session.refresh.assert_awaited_once_with(transfer)


@pytest.mark.asyncio
async def test_decide_former_owner_role_commits():
    ws_id = uuid.uuid4()
    transfer_id = uuid.uuid4()
    former_owner_id = uuid.uuid4()
    nominee_id = uuid.uuid4()
    now = datetime.now(UTC)

    ws = Workspace(id=ws_id, name="Acme", slug="acme", status=WorkspaceStatus.ACTIVE.value)
    transfer = WorkspaceOwnershipTransfer(
        id=transfer_id,
        workspace_id=ws_id,
        nominated_by_user_id=former_owner_id,
        nominee_user_id=nominee_id,
        status=TransferStatus.ACCEPTED.value,
        former_owner_choice=FormerOwnerChoice.STAY.value,
        decision_status=DecisionStatus.PENDING.value,
        decision_deadline_at=now + timedelta(days=20),
    )
    former_member = WorkspaceMember(
        workspace_id=ws_id,
        user_id=former_owner_id,
        role="MEMBER",
        status=MemberStatus.TRANSFER_PENDING.value,
        is_deleted=False,
    )

    session = _make_session_with_sequence([ws, transfer, now, former_member, None, None, None])
    service = WorkspaceTransferService()

    res = await service.decide_former_owner_role(
        session=session,
        workspace_id=ws_id,
        transfer_id=transfer_id,
        current_user_id=nominee_id,
        decision="ADMIN",
        notes="Promoted to admin",
    )

    assert res.decision_status == DecisionStatus.DECIDED_ADMIN.value
    assert former_member.role == "ADMIN"
    assert former_member.status == MemberStatus.ACTIVE.value
    session.commit.assert_awaited_once()
    session.refresh.assert_awaited_once_with(transfer)


def test_worm_compat_migration_metadata_and_sql():
    import importlib.util
    from pathlib import Path

    path = Path("backend/database/migrations/versions/20261204_p0_3_worm_compat.py")
    spec = importlib.util.spec_from_file_location("worm_compat", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    assert len(mod.revision) <= 32
    assert mod.down_revision == "20261203_p1_chat_message_index"
    up_sql = mod._build_function_sql(allow_single_assign_response_notes_on_choice=True)
    down_sql = mod._build_function_sql(allow_single_assign_response_notes_on_choice=False)
    assert "OLD.response_notes IS NOT NULL AND NEW.response_notes IS DISTINCT FROM OLD.response_notes" in up_sql
    assert "NEW.response_notes IS DISTINCT FROM OLD.response_notes" in down_sql
