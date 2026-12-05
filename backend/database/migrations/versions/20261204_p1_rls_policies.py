"""PostgreSQL Row-Level Security (RLS) enforcement across tenant & auth tables.

Revision ID: 20261204_p1_rls_policies
Revises: 20261204_p1_5_infra_hardening
Create Date: 2026-12-04 09:35:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "20261204_p1_rls_policies"
down_revision = "20261204_p1_5_infra_hardening"
branch_labels = None
depends_on = None


# Tables scoped by `tenant_id` (UUID or VARCHAR)
TENANT_ID_TABLES = [
    "documents",
    "document_versions",
    "document_chunks",
    "chunk_relationships",
    "chunk_embeddings",
    "embedding_jobs",
    "vector_index_metadata",
    "vector_reindex_jobs",
    "chat_sessions",
    "chat_messages",
    "notifications",
    "notification_delivery_logs",
    "workspace_webhooks",
    "workspace_domains",
    "workspace_settings_history",
    "workspace_usages",
    "workspace_user_quotas",
    "workspace_user_usages",
    "identity_providers",
    "audit_logs",
    "health_scan_jobs",
    "stale_embedding_records",
    "alert_rules",
    "alert_history",
    "query_analytics_records",
    "tenant_quotas",
    "token_usages",
    "golden_datasets",
    "evaluation_runs",
    "llm_audit_records",
    "health_logs",
    "quarantine_logs",
    "reflection_logs",
    "circuit_breaker_events",
    "healing_actions_log",
    "self_healing_policies",
    "retrieval_sla_logs",
    "retrieval_queries",
    "scoring_logs",
    "policies",
    "policy_violation_audits",
    "validation_logs",
    "bulk_batches",
    "document_events",
    "failed_job_diagnostics",
    "processing_jobs",
    "processing_job_audit_logs",
    "processing_job_steps",
    "storage_objects",
]

# Tables scoped by `workspace_id`
WORKSPACE_ID_TABLES = [
    "folders",
    "notification_outbox",
    "workspace_settings",
    "workspace_invitations",
    "workspace_invitation_redemptions",
    "workspace_join_codes",
    "workspace_join_code_redemptions",
    "workspace_access_requests",
    "workspace_former_owner_departures",
    "workspace_ownership_transfers",
    "workspace_ownership_role_reminders",
    "feature_flag_workspace_rules",
]

# User/Auth-owned tables scoped by `user_id`
USER_ID_TABLES = [
    "user_sessions",
    "password_recovery_otps",
    "sso_identities",
]


def upgrade() -> None:
    tenant_list_sql = ", ".join(f"'{t}'" for t in TENANT_ID_TABLES)
    ws_list_sql = ", ".join(f"'{t}'" for t in WORKSPACE_ID_TABLES)
    user_list_sql = ", ".join(f"'{t}'" for t in USER_ID_TABLES)

    op.execute(
        sa.text(
            f"""
            DO $$
            DECLARE
                tbl TEXT;
            BEGIN
                -- 1. Tenant-scoped tables (tenant_id)
                FOREACH tbl IN ARRAY ARRAY[{tenant_list_sql}] LOOP
                    IF EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_schema = 'public' AND table_name = tbl AND column_name = 'tenant_id'
                    ) THEN
                        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY;', tbl);
                        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY;', tbl);
                        EXECUTE format('DROP POLICY IF EXISTS rls_tenant_isolation ON %I;', tbl);
                        EXECUTE format(
                            'CREATE POLICY rls_tenant_isolation ON %I USING ('
                            'current_setting(''app.is_platform_admin'', true) = ''true'' '
                            'OR current_setting(''app.rls_bypass'', true) = ''true'' '
                            'OR tenant_id::text = NULLIF(current_setting(''app.current_tenant_id'', true), '''')'
                            ') WITH CHECK ('
                            'current_setting(''app.is_platform_admin'', true) = ''true'' '
                            'OR current_setting(''app.rls_bypass'', true) = ''true'' '
                            'OR tenant_id::text = NULLIF(current_setting(''app.current_tenant_id'', true), '''')'
                            ');',
                            tbl
                        );
                    END IF;
                END LOOP;

                -- 2. Workspace-scoped tables (workspace_id)
                FOREACH tbl IN ARRAY ARRAY[{ws_list_sql}] LOOP
                    IF EXISTS (
                        SELECT 1 FROM information_schema.columns
                        WHERE table_schema = 'public' AND table_name = tbl AND column_name = 'workspace_id'
                    ) THEN
                        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY;', tbl);
                        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY;', tbl);
                        EXECUTE format('DROP POLICY IF EXISTS rls_workspace_isolation ON %I;', tbl);
                        EXECUTE format(
                            'CREATE POLICY rls_workspace_isolation ON %I USING ('
                            'current_setting(''app.is_platform_admin'', true) = ''true'' '
                            'OR current_setting(''app.rls_bypass'', true) = ''true'' '
                            'OR workspace_id::text = NULLIF(current_setting(''app.current_tenant_id'', true), '''')'
                            ') WITH CHECK ('
                            'current_setting(''app.is_platform_admin'', true) = ''true'' '
                            'OR current_setting(''app.rls_bypass'', true) = ''true'' '
                            'OR workspace_id::text = NULLIF(current_setting(''app.current_tenant_id'', true), '''')'
                            ');',
                            tbl
                        );
                    END IF;
                END LOOP;

                -- 3. workspace_members (current tenant OR own user memberships)
                IF EXISTS (
                    SELECT 1 FROM information_schema.tables
                    WHERE table_schema = 'public' AND table_name = 'workspace_members'
                ) THEN
                    ALTER TABLE workspace_members ENABLE ROW LEVEL SECURITY;
                    ALTER TABLE workspace_members FORCE ROW LEVEL SECURITY;
                    DROP POLICY IF EXISTS rls_workspace_member_isolation ON workspace_members;
                    CREATE POLICY rls_workspace_member_isolation ON workspace_members
                        USING (
                            current_setting('app.is_platform_admin', true) = 'true'
                            OR current_setting('app.rls_bypass', true) = 'true'
                            OR workspace_id::text = NULLIF(current_setting('app.current_tenant_id', true), '')
                            OR user_id::text = NULLIF(current_setting('app.current_user_id', true), '')
                        )
                        WITH CHECK (
                            current_setting('app.is_platform_admin', true) = 'true'
                            OR current_setting('app.rls_bypass', true) = 'true'
                            OR workspace_id::text = NULLIF(current_setting('app.current_tenant_id', true), '')
                        );
                END IF;

                -- 4. workspaces (current tenant, member workspaces, or platform admin)
                IF EXISTS (
                    SELECT 1 FROM information_schema.tables
                    WHERE table_schema = 'public' AND table_name = 'workspaces'
                ) THEN
                    ALTER TABLE workspaces ENABLE ROW LEVEL SECURITY;
                    ALTER TABLE workspaces FORCE ROW LEVEL SECURITY;
                    DROP POLICY IF EXISTS rls_workspaces_isolation ON workspaces;
                    CREATE POLICY rls_workspaces_isolation ON workspaces
                        USING (
                            current_setting('app.is_platform_admin', true) = 'true'
                            OR current_setting('app.rls_bypass', true) = 'true'
                            OR id::text = NULLIF(current_setting('app.current_tenant_id', true), '')
                            OR EXISTS (
                                SELECT 1 FROM workspace_members wm
                                WHERE wm.workspace_id = workspaces.id
                                  AND wm.user_id::text = NULLIF(current_setting('app.current_user_id', true), '')
                                  AND wm.is_deleted IS FALSE
                            )
                        )
                        WITH CHECK (
                            current_setting('app.is_platform_admin', true) = 'true'
                            OR current_setting('app.rls_bypass', true) = 'true'
                            OR id::text = NULLIF(current_setting('app.current_tenant_id', true), '')
                        );
                END IF;

                -- 5. users (self or platform admin / controlled auth bypass)
                IF EXISTS (
                    SELECT 1 FROM information_schema.tables
                    WHERE table_schema = 'public' AND table_name = 'users'
                ) THEN
                    ALTER TABLE users ENABLE ROW LEVEL SECURITY;
                    ALTER TABLE users FORCE ROW LEVEL SECURITY;
                    DROP POLICY IF EXISTS rls_users_self_isolation ON users;
                    CREATE POLICY rls_users_self_isolation ON users
                        USING (
                            current_setting('app.is_platform_admin', true) = 'true'
                            OR current_setting('app.rls_bypass', true) = 'true'
                            OR id::text = NULLIF(current_setting('app.current_user_id', true), '')
                        )
                        WITH CHECK (
                            current_setting('app.is_platform_admin', true) = 'true'
                            OR current_setting('app.rls_bypass', true) = 'true'
                            OR id::text = NULLIF(current_setting('app.current_user_id', true), '')
                        );
                END IF;

                -- 6. User/Auth-owned tables (user_sessions, password_recovery_otps, sso_identities)
                FOREACH tbl IN ARRAY ARRAY[{user_list_sql}] LOOP
                    IF EXISTS (
                        SELECT 1 FROM information_schema.tables
                        WHERE table_schema = 'public' AND table_name = tbl
                    ) THEN
                        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY;', tbl);
                        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY;', tbl);
                        EXECUTE format('DROP POLICY IF EXISTS rls_user_owned_isolation ON %I;', tbl);
                        EXECUTE format(
                            'CREATE POLICY rls_user_owned_isolation ON %I USING ('
                            'current_setting(''app.is_platform_admin'', true) = ''true'' '
                            'OR current_setting(''app.rls_bypass'', true) = ''true'' '
                            'OR user_id::text = NULLIF(current_setting(''app.current_user_id'', true), '''')'
                            ') WITH CHECK ('
                            'current_setting(''app.is_platform_admin'', true) = ''true'' '
                            'OR current_setting(''app.rls_bypass'', true) = ''true'' '
                            'OR user_id::text = NULLIF(current_setting(''app.current_user_id'', true), '''')'
                            ');',
                            tbl
                        );
                    END IF;
                END LOOP;

                -- 7. Ensure restricted NOSUPERUSER NOBYPASSRLS application role (raguard_app)
                --    exists and has minimal DML privileges without superuser/bypassrls.
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'raguard_app') THEN
                    CREATE ROLE raguard_app NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
                END IF;
                GRANT USAGE ON SCHEMA public TO raguard_app;
                GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO raguard_app;
                GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO raguard_app;
            END $$;
            """
        )
    )


def downgrade() -> None:
    all_tables = TENANT_ID_TABLES + WORKSPACE_ID_TABLES + USER_ID_TABLES + [
        "workspace_members",
        "workspaces",
        "users",
    ]
    all_sql = ", ".join(f"'{t}'" for t in all_tables)
    op.execute(
        sa.text(
            f"""
            DO $$
            DECLARE
                tbl TEXT;
            BEGIN
                FOREACH tbl IN ARRAY ARRAY[{all_sql}] LOOP
                    IF EXISTS (
                        SELECT 1 FROM information_schema.tables
                        WHERE table_schema = 'public' AND table_name = tbl
                    ) THEN
                        EXECUTE format('DROP POLICY IF EXISTS rls_tenant_isolation ON %I;', tbl);
                        EXECUTE format('DROP POLICY IF EXISTS rls_workspace_isolation ON %I;', tbl);
                        EXECUTE format('DROP POLICY IF EXISTS rls_workspace_member_isolation ON %I;', tbl);
                        EXECUTE format('DROP POLICY IF EXISTS rls_workspaces_isolation ON %I;', tbl);
                        EXECUTE format('DROP POLICY IF EXISTS rls_users_self_isolation ON %I;', tbl);
                        EXECUTE format('DROP POLICY IF EXISTS rls_user_owned_isolation ON %I;', tbl);
                        EXECUTE format('ALTER TABLE %I NO FORCE ROW LEVEL SECURITY;', tbl);
                        EXECUTE format('ALTER TABLE %I DISABLE ROW LEVEL SECURITY;', tbl);
                    END IF;
                END LOOP;
            END $$;
            """
        )
    )
