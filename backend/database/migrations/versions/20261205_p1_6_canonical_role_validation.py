"""WP-P1-6 Closure: Normalize six audited legacy workspace_members roles and validate canonical constraints.

Revision ID: 20261205_p1_6_canonical_role_validation
Revises: 20261204_p1_rls_policies
Create Date: 2026-12-05 17:13:00.000000

Audit Rationale:
    Enterprise-1 read-only closure audit identified exactly six pre-existing
    non-canonical role rows in workspace_members:
      - 2 historical WORKSPACE_OWNER (INACTIVE) -> OWNER (status preserved INACTIVE)
      - 3 lowercase admin (ACTIVE) -> ADMIN
      - 1 lowercase member (ACTIVE) -> MEMBER
    This migration performs guarded PK-scoped updates (preserving all other
    columns including status and is_deleted) and validates both
    chk_workspace_members_canonical_role and chk_workspace_invitations_canonical_role.
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20261205_p1_6_canonical_role_validation"
down_revision: str | None = "20261204_p1_rls_policies"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_AUDITED_MAPPINGS: tuple[tuple[str, str, str, str], ...] = (
    ("4ea0d4e3-af9c-4a01-838d-058ce6fff62b", "WORKSPACE_OWNER", "OWNER", "INACTIVE"),
    ("5249198f-2d2e-4447-95ad-11f335879c15", "WORKSPACE_OWNER", "OWNER", "INACTIVE"),
    ("b03fab3a-0faa-458b-8308-db87a51b19f8", "admin", "ADMIN", "ACTIVE"),
    ("c625c80d-382b-40b8-86f5-31fc0bf0a53e", "admin", "ADMIN", "ACTIVE"),
    ("f8a3a508-8280-45d3-8870-598908c58ecc", "admin", "ADMIN", "ACTIVE"),
    ("31ee351f-6be0-4881-a272-bf1ce462f7f3", "member", "MEMBER", "ACTIVE"),
)


def upgrade() -> None:
    for pk, old_role, new_role, expected_status in _AUDITED_MAPPINGS:
        op.execute(
            sa.text(
                f"""
                DO $$
                DECLARE
                    v_exists boolean;
                    v_updated integer;
                BEGIN
                    SELECT EXISTS (
                        SELECT 1 FROM workspace_members WHERE id = '{pk}'::uuid
                    ) INTO v_exists;

                    IF v_exists THEN
                        UPDATE workspace_members
                        SET role = '{new_role}'
                        WHERE id = '{pk}'::uuid
                          AND role = '{old_role}'
                          AND status = '{expected_status}'
                          AND is_deleted IS FALSE;

                        GET DIAGNOSTICS v_updated = ROW_COUNT;
                        IF v_updated <> 1 THEN
                            RAISE EXCEPTION
                                'Canonical role guard failed for % (expected role=%, status=%, updated=%)',
                                '{pk}', '{old_role}', '{expected_status}', v_updated;
                        END IF;
                    END IF;
                END $$;
                """
            )
        )

    op.execute(
        sa.text(
            "ALTER TABLE workspace_members VALIDATE CONSTRAINT chk_workspace_members_canonical_role;"
        )
    )
    op.execute(
        sa.text(
            "ALTER TABLE workspace_invitations VALIDATE CONSTRAINT chk_workspace_invitations_canonical_role;"
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "ALTER TABLE workspace_invitations DROP CONSTRAINT IF EXISTS chk_workspace_invitations_canonical_role;"
        )
    )
    op.execute(
        sa.text(
            """
            ALTER TABLE workspace_invitations
            ADD CONSTRAINT chk_workspace_invitations_canonical_role
            CHECK (UPPER(BTRIM(role)) IN ('ADMIN', 'MEMBER')) NOT VALID;
            """
        )
    )
    op.execute(
        sa.text(
            "ALTER TABLE workspace_members DROP CONSTRAINT IF EXISTS chk_workspace_members_canonical_role;"
        )
    )
    op.execute(
        sa.text(
            """
            ALTER TABLE workspace_members
            ADD CONSTRAINT chk_workspace_members_canonical_role
            CHECK (UPPER(BTRIM(role)) IN ('OWNER', 'ADMIN', 'MEMBER')) NOT VALID;
            """
        )
    )

    for pk, old_role, new_role, expected_status in _AUDITED_MAPPINGS:
        op.execute(
            sa.text(
                f"""
                UPDATE workspace_members
                SET role = '{old_role}'
                WHERE id = '{pk}'::uuid
                  AND role = '{new_role}'
                  AND status = '{expected_status}'
                  AND is_deleted IS FALSE;
                """
            )
        )
