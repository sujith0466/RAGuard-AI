"""Unit & migration verification tests for PostgreSQL Row-Level Security (RLS)."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import uuid

import pytest

from backend.core.auth.context import UserContext
from backend.core.dependencies.auth import get_current_user
from backend.core.permissions.rbac import Role
from backend.database.rls import (
    RLSContext,
    apply_rls_context,
    apply_rls_context_to_sync_connection,
    get_rls_context,
    reset_rls_context,
    set_rls_context,
)


def test_rls_context_var_and_sync_connection_uses_is_local_true():
    tok = set_rls_context(tenant_id="ws-1", user_id="u-1", is_platform_admin=False)
    try:
        ctx = get_rls_context()
        assert ctx == RLSContext(tenant_id="ws-1", user_id="u-1", is_platform_admin=False, bypass=False)

        conn = MagicMock()
        conn.dialect.name = "postgresql"
        apply_rls_context_to_sync_connection(conn)
        conn.execute.assert_called_once()
        sql_str = str(conn.execute.call_args[0][0])
        params = conn.execute.call_args[0][1]
        assert "set_config('app.current_tenant_id', :tenant_id, true)" in sql_str
        assert "set_config('app.current_user_id', :user_id, true)" in sql_str
        assert "set_config('app.is_platform_admin', :is_platform_admin, true)" in sql_str
        assert params == {
            "tenant_id": "ws-1",
            "user_id": "u-1",
            "is_platform_admin": "false",
            "bypass": "false",
        }
    finally:
        reset_rls_context(tok)


@pytest.mark.asyncio
async def test_apply_rls_context_noop_on_sqlite_and_executes_on_postgres():
    sqlite_session = AsyncMock()
    sqlite_session.get_bind = MagicMock(return_value=SimpleNamespace(dialect=SimpleNamespace(name="sqlite")))
    await apply_rls_context(sqlite_session, tenant_id="ws-1", user_id="u-1")
    sqlite_session.execute.assert_not_awaited()

    pg_session = AsyncMock()
    pg_session.get_bind = MagicMock(return_value=SimpleNamespace(dialect=SimpleNamespace(name="postgresql")))
    await apply_rls_context(pg_session, tenant_id="ws-1", user_id="u-1", is_platform_admin=True)
    pg_session.execute.assert_awaited_once()
    params = pg_session.execute.call_args[0][1]
    assert params["is_platform_admin"] == "true"


@pytest.mark.asyncio
async def test_get_current_user_populates_rls_context_and_blocks_simulated_platform_admin():
    uid = uuid.uuid4()
    ws_id = uuid.uuid4()
    user_ctx = UserContext(
        id=uid,
        email="pa@raguard.ai",
        role=Role.PLATFORM_ADMIN,
        tenant_id=str(ws_id),
        demo_simulated=True,
    )
    ctx = await get_current_user(user_ctx)
    assert ctx.id == uid
    rls = get_rls_context()
    assert rls.tenant_id == str(ws_id)
    assert rls.user_id == str(uid)
    assert rls.is_platform_admin is False


def test_rls_migration_covers_all_critical_tables_and_forces_rls():
    path = Path("backend/database/migrations/versions/20261204_p1_rls_policies.py")
    spec = importlib.util.spec_from_file_location("p1_rls", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    assert len(mod.revision) <= 32
    assert mod.down_revision == "20261204_p1_5_infra_hardening"

    src = path.read_text(encoding="utf-8")
    assert "ENABLE ROW LEVEL SECURITY" in src
    assert "FORCE ROW LEVEL SECURITY" in src
    assert "NULLIF(current_setting(" in src
    for tbl in (
        "users",
        "user_sessions",
        "password_recovery_otps",
        "sso_identities",
        "workspaces",
        "workspace_members",
        "documents",
        "document_versions",
        "document_chunks",
        "chat_sessions",
        "chat_messages",
        "folders",
        "audit_logs",
        "notifications",
        "workspace_webhooks",
        "identity_providers",
        "workspace_ownership_transfers",
    ):
        assert tbl in src, f"Missing RLS coverage for {tbl}"


def test_pgbouncer_disables_asyncpg_statement_cache():
    from unittest.mock import patch
    from backend.database.engine import _state, get_engine

    _state.fallback_engine = None
    fake_db_settings = SimpleNamespace(
        url="postgresql+asyncpg://raguard_app:pw@localhost:5432/raguard_db",
        use_pgbouncer=True,
        pgbouncer_url="postgresql+asyncpg://raguard_app:pw@pgbouncer:6432/raguard_db",
        echo=False,
        pool_size=5,
        max_overflow=5,
        pool_timeout=10,
        pool_recycle=1800,
    )
    with patch("backend.database.engine.get_settings", return_value=SimpleNamespace(database=fake_db_settings)), \
         patch("backend.database.engine.create_async_engine") as mock_create, \
         patch("backend.database.engine.event.listens_for", return_value=lambda fn: fn):
        get_engine()
        kwargs = mock_create.call_args.kwargs
        assert kwargs.get("connect_args", {}).get("statement_cache_size") == 0
    _state.fallback_engine = None
