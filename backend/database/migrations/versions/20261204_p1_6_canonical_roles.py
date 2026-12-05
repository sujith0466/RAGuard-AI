"""WP-P1-6: Canonical role governance (remove VIEWER defaults & enforce DB CHECK constraints).

Revision ID: 20261204_p1_6_canonical_roles
Revises: 20261204_p0_3_worm_compat
Create Date: 2026-12-04 09:05:00.000000
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261204_p1_6_canonical_roles"
down_revision: str | None = "20261204_p0_3_worm_compat"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Replace users.role server default from 'viewer' to 'member' without altering existing data
    op.alter_column(
        "users",
        "role",
        existing_type=sa.String(length=50),
        server_default=sa.text("'member'"),
        existing_nullable=False,
    )

    # 2. Enforce canonical workspace roles at the PostgreSQL boundary (NOT VALID for safe rollout)
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'chk_workspace_members_canonical_role'
            ) THEN
                ALTER TABLE workspace_members
                ADD CONSTRAINT chk_workspace_members_canonical_role
                CHECK (UPPER(BTRIM(role)) IN ('OWNER', 'ADMIN', 'MEMBER')) NOT VALID;
            END IF;
        END $$;
        """
    )

    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'chk_workspace_invitations_canonical_role'
            ) THEN
                ALTER TABLE workspace_invitations
                ADD CONSTRAINT chk_workspace_invitations_canonical_role
                CHECK (UPPER(BTRIM(role)) IN ('ADMIN', 'MEMBER')) NOT VALID;
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE workspace_invitations DROP CONSTRAINT IF EXISTS chk_workspace_invitations_canonical_role;")
    op.execute("ALTER TABLE workspace_members DROP CONSTRAINT IF EXISTS chk_workspace_members_canonical_role;")
    op.alter_column(
        "users",
        "role",
        existing_type=sa.String(length=50),
        server_default=sa.text("'viewer'"),
        existing_nullable=False,
    )
