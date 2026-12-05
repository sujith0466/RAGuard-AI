"""Live PostgreSQL 15 Row-Level Security (RLS) Integration Tests.

Executes against an isolated disposable database (never raguard_db) when
LIVE_PG_VERIFY_URL is provided in the environment.
"""

import asyncio
import os
import uuid

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from backend.database.rls import (
    apply_rls_context,
    apply_rls_context_to_sync_connection,
    clear_rls_context,
    get_rls_context,
    reset_rls_context,
    rls_context_scope,
    set_rls_context,
)


LIVE_URL = os.getenv("LIVE_PG_VERIFY_URL", "")
LIVE_APP_URL = os.getenv("LIVE_PG_APP_VERIFY_URL", "")
pytestmark = pytest.mark.skipif(not LIVE_URL, reason="LIVE_PG_VERIFY_URL not set")


@pytest.mark.asyncio
async def test_live_rls_catalog_force_and_isolation():
    admin_engine = create_async_engine(LIVE_URL, poolclass=NullPool)
    ws_a = str(uuid.uuid4())
    ws_b = str(uuid.uuid4())
    user_a = str(uuid.uuid4())
    user_b = str(uuid.uuid4())
    folder_a = str(uuid.uuid4())
    folder_b = str(uuid.uuid4())

    app_engine = None
    try:
        async with admin_engine.begin() as conn:
            # 1. Verify RLS + FORCE RLS in pg_class for core tables
            res = await conn.execute(
                text(
                    "SELECT relname, relrowsecurity, relforcerowsecurity "
                    "FROM pg_class WHERE relname IN ("
                    "'users', 'user_sessions', 'workspaces', 'workspace_members', "
                    "'audit_logs', 'folders'"
                    ") ORDER BY relname"
                )
            )
            rows = res.fetchall()
            assert len(rows) == 6
            for relname, rls_on, force_on in rows:
                assert rls_on is True, f"{relname} missing ENABLE ROW LEVEL SECURITY"
                assert force_on is True, f"{relname} missing FORCE ROW LEVEL SECURITY"

            # 2. Verify restricted roles (raguard_app and disposable raguard_ent1_app) are NOSUPERUSER NOBYPASSRLS
            await conn.execute(
                text(
                    "DO $$ BEGIN "
                    "IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'raguard_ent1_app') THEN "
                    "CREATE ROLE raguard_ent1_app LOGIN PASSWORD 'verify_only' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS; "
                    "END IF; "
                    "END $$;"
                )
            )
            await conn.execute(text("GRANT USAGE ON SCHEMA public TO raguard_ent1_app"))
            await conn.execute(text("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO raguard_ent1_app"))
            await conn.execute(text("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO raguard_ent1_app"))

            role_rows = (
                await conn.execute(
                    text("SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname IN ('raguard_app', 'raguard_ent1_app')")
                )
            ).fetchall()
            assert len(role_rows) >= 1
            for rname, rsuper, rbypass in role_rows:
                assert rsuper is False, f"{rname} must be NOSUPERUSER"
                assert rbypass is False, f"{rname} must be NOBYPASSRLS"

            # 3. Seed synthetic Tenant A & Tenant B data under admin/bypass
            await conn.execute(text("SELECT set_config('app.rls_bypass', 'true', true)"))
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, role, is_active, is_verified, is_deleted, created_at, updated_at) "
                    "VALUES (:ua, :ea, 'member', true, true, false, now(), now()), "
                    "(:ub, :eb, 'member', true, true, false, now(), now())"
                ),
                {"ua": user_a, "ea": f"a-{user_a[:8]}@example.com", "ub": user_b, "eb": f"b-{user_b[:8]}@example.com"},
            )
            await conn.execute(
                text(
                    "INSERT INTO workspaces (id, name, slug, public_id, status, provisioning_status, storage_prefix, qdrant_namespace, is_deleted, created_at, updated_at) "
                    "VALUES (:wa, 'WS A', :sa, :pa, 'ACTIVE', 'READY', :spa, :qna, false, now(), now()), "
                    "(:wb, 'WS B', :sb, :pb, 'ACTIVE', 'READY', :spb, :qnb, false, now(), now())"
                ),
                {
                    "wa": ws_a, "sa": f"ws-a-{ws_a[:8]}", "pa": f"pub-a-{ws_a[:8]}", "spa": f"s3://{ws_a}", "qna": f"q_{ws_a[:8]}",
                    "wb": ws_b, "sb": f"ws-b-{ws_b[:8]}", "pb": f"pub-b-{ws_b[:8]}", "spb": f"s3://{ws_b}", "qnb": f"q_{ws_b[:8]}",
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO folders (id, workspace_id, name, slug, depth, path, document_count, version, is_deleted, created_at, updated_at) "
                    "VALUES (:fa, :wa, 'Folder A', 'folder-a', 0, '/folder-a', 0, 1, false, now(), now()), "
                    "(:fb, :wb, 'Folder B', 'folder-b', 0, '/folder-b', 0, 1, false, now(), now())"
                ),
                {"fa": folder_a, "wa": ws_a, "fb": folder_b, "wb": ws_b},
            )

        app_url = LIVE_APP_URL or LIVE_URL.replace(LIVE_URL.split("://", 1)[1].split("@", 1)[0], "raguard_ent1_app:verify_only")
        app_engine = create_async_engine(app_url, poolclass=NullPool)

        # 4. Tenant A context via NOSUPERUSER NOBYPASSRLS role: sees ONLY folder_a & user_a
        async with app_engine.begin() as conn:
            await conn.execute(
                text(
                    "SELECT set_config('app.current_tenant_id', :wa, true), "
                    "set_config('app.current_user_id', :ua, true), "
                    "set_config('app.is_platform_admin', 'false', true), "
                    "set_config('app.rls_bypass', 'false', true)"
                ),
                {"wa": ws_a, "ua": user_a},
            )
            assert (await conn.execute(text("SELECT id::text FROM folders"))).scalars().all() == [folder_a]
            assert (await conn.execute(text("SELECT id::text FROM users"))).scalars().all() == [user_a]
            assert (await conn.execute(text("UPDATE folders SET name = 'Hacked' WHERE id = :fb"), {"fb": folder_b})).rowcount == 0
            assert (await conn.execute(text("DELETE FROM folders WHERE id = :fb"), {"fb": folder_b})).rowcount == 0

            with pytest.raises(DBAPIError):
                await conn.execute(
                    text(
                        "INSERT INTO folders (id, workspace_id, name, slug, depth, path, document_count, version, is_deleted, created_at, updated_at) "
                        "VALUES (:fx, :wb, 'Cross', 'cross', 0, '/cross', 0, 1, false, now(), now())"
                    ),
                    {"fx": str(uuid.uuid4()), "wb": ws_b},
                )

        # 5. Missing / empty / invalid context fails closed (0 rows)
        async with app_engine.begin() as conn:
            assert (await conn.execute(text("SELECT id FROM folders"))).fetchall() == []
            assert (await conn.execute(text("SELECT id FROM users"))).fetchall() == []

        async with app_engine.begin() as conn:
            await conn.execute(text("SELECT set_config('app.current_tenant_id', 'not-a-uuid', true)"))
            assert (await conn.execute(text("SELECT id FROM folders"))).fetchall() == []

        # 6. Platform Admin context sees both
        async with app_engine.begin() as conn:
            await conn.execute(text("SELECT set_config('app.is_platform_admin', 'true', true)"))
            all_folders = set(
                (await conn.execute(text("SELECT id::text FROM folders WHERE id IN (:fa, :fb)"), {"fa": folder_a, "fb": folder_b})).scalars().all()
            )
            assert all_folders == {folder_a, folder_b}

        # 7. Cleanup synthetic rows
        async with admin_engine.begin() as conn:
            await conn.execute(text("SELECT set_config('app.rls_bypass', 'true', true)"))
            await conn.execute(text("DELETE FROM folders WHERE id IN (:fa, :fb)"), {"fa": folder_a, "fb": folder_b})
            await conn.execute(text("DELETE FROM workspaces WHERE id IN (:wa, :wb)"), {"wa": ws_a, "wb": ws_b})
            await conn.execute(text("DELETE FROM users WHERE id IN (:ua, :ub)"), {"ua": user_a, "ub": user_b})
    finally:
        if app_engine is not None:
            await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_live_rls_pool_reuse_rollback_and_trusted_auth_lookup():
    admin_engine = create_async_engine(LIVE_URL, poolclass=NullPool)
    app_url = LIVE_APP_URL or LIVE_URL.replace(LIVE_URL.split("://", 1)[1].split("@", 1)[0], "raguard_ent1_app:verify_only")
    app_engine = create_async_engine(app_url, pool_size=1, max_overflow=0)

    @event.listens_for(app_engine.sync_engine, "begin")
    def _bind(conn):
        apply_rls_context_to_sync_connection(conn)

    Session = async_sessionmaker(bind=app_engine, class_=AsyncSession, expire_on_commit=False)
    ws_a = str(uuid.uuid4())
    user_a = str(uuid.uuid4())
    folder_a = str(uuid.uuid4())
    email_a = f"pool-{user_a[:8]}@example.com"
    slug_a = f"pool-ws-{ws_a[:8]}"

    try:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO users (id, email, role, is_active, is_verified, is_deleted, created_at, updated_at) VALUES (:u, :e, 'member', true, true, false, now(), now())"),
                {"u": user_a, "e": email_a},
            )
            await conn.execute(
                text(
                    "INSERT INTO workspaces (id, name, slug, public_id, status, provisioning_status, storage_prefix, qdrant_namespace, is_deleted, created_at, updated_at) "
                    "VALUES (:w, 'PoolWS', :s, :p, 'ACTIVE', 'READY', :sp, :qn, false, now(), now())"
                ),
                {"w": ws_a, "s": slug_a, "p": f"pool-p-{ws_a[:8]}", "sp": f"s3://{ws_a}", "qn": f"q_{ws_a[:8]}"},
            )
            await conn.execute(
                text(
                    "INSERT INTO folders (id, workspace_id, name, slug, depth, path, document_count, version, is_deleted, created_at, updated_at) "
                    "VALUES (:f, :w, 'PoolF', 'poolf', 0, '/poolf', 0, 1, false, now(), now())"
                ),
                {"f": folder_a, "w": ws_a},
            )

        # Tx 1: Tenant A sees folder_a
        with rls_context_scope(tenant_id=ws_a, user_id=user_a):
            async with Session() as s:
                async with s.begin():
                    assert (await s.execute(text("SELECT id::text FROM folders"))).scalars().all() == [folder_a]

        # Tx 2 on SAME single pooled connection with default empty context: MUST see 0 rows
        async with Session() as s:
            async with s.begin():
                assert (await s.execute(text("SELECT id::text FROM folders"))).scalars().all() == []

        # Tx 3: Trusted unauthenticated auth lookup via apply_rls_context(bypass=True) succeeds under raguard_ent1_app
        async with Session() as s:
            async with s.begin():
                await apply_rls_context(s, bypass=True)
                found_uid = (await s.execute(text("SELECT id::text FROM users WHERE email = :e"), {"e": email_a})).scalar_one()
                found_ws = (await s.execute(text("SELECT id::text FROM workspaces WHERE slug = :s"), {"s": slug_a})).scalar_one()
                assert found_uid == user_a
                assert found_ws == ws_a

        # Tx 4: Next transaction on SAME connection still has zero leakage!
        async with Session() as s:
            async with s.begin():
                assert (await s.execute(text("SELECT id::text FROM users"))).scalars().all() == []

        # Tx 5: Rollback clears transaction-local context
        with rls_context_scope(tenant_id=ws_a, user_id=user_a):
            async with Session() as s:
                await s.begin()
                await s.rollback()
        assert get_rls_context().tenant_id == ""

        # Cleanup
        async with admin_engine.begin() as conn:
            await conn.execute(text("DELETE FROM folders WHERE id = :f"), {"f": folder_a})
            await conn.execute(text("DELETE FROM workspaces WHERE id = :w"), {"w": ws_a})
            await conn.execute(text("DELETE FROM users WHERE id = :u"), {"u": user_a})
    finally:
        await app_engine.dispose()
        await admin_engine.dispose()


@pytest.mark.asyncio
async def test_rls_context_async_task_isolation_and_celery_hooks():
    from backend.tasks.celery_app import cleanup_task_trace_context, extract_task_trace_context

    clear_rls_context()
    assert get_rls_context().tenant_id == ""

    async def _child_task():
        return get_rls_context().tenant_id

    # Parent sets context inside scope; child created after scope exit must see empty context
    with rls_context_scope(tenant_id="ws-parent", user_id="u-parent"):
        assert get_rls_context().tenant_id == "ws-parent"
    t_after = asyncio.create_task(_child_task())
    assert await t_after == ""

    # Celery prerun binds tenant_id and postrun clears it
    extract_task_trace_context(task_id="t1", kwargs={"tenant_id": "ws-celery"})
    assert get_rls_context().tenant_id == "ws-celery"
    cleanup_task_trace_context(task_id="t1")
    assert get_rls_context().tenant_id == ""
