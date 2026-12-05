"""WP-P1-5 Infrastructure Hardening: partial unique indexes on users for soft-delete support.

Revision ID: 20261204_p1_5_infra_hardening
Revises: 20261204_p1_6_canonical_roles
Create Date: 2026-12-04 09:30:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = "20261204_p1_5_infra_hardening"
down_revision = "20261204_p1_6_canonical_roles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Drop legacy global unique constraints/indexes if present and replace with
    # partial unique indexes scoped to non-deleted users (is_deleted IS FALSE).
    op.execute(
        sa.text(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'users_email_key') THEN
                    ALTER TABLE users DROP CONSTRAINT users_email_key;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'users_username_key') THEN
                    ALTER TABLE users DROP CONSTRAINT users_username_key;
                END IF;
            END $$;
            """
        )
    )
    op.execute(sa.text("DROP INDEX IF EXISTS ix_users_email;"))
    op.execute(sa.text("DROP INDEX IF EXISTS ix_users_username;"))
    op.execute(
        sa.text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_users_email_active_unique "
            "ON users (email) WHERE is_deleted IS FALSE;"
        )
    )
    op.execute(
        sa.text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_users_username_active_unique "
            "ON users (username) WHERE is_deleted IS FALSE AND username IS NOT NULL;"
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DROP INDEX IF EXISTS ix_users_username_active_unique;"))
    op.execute(sa.text("DROP INDEX IF EXISTS ix_users_email_active_unique;"))
    op.execute(sa.text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_email ON users (email);"))
    op.execute(sa.text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_username ON users (username);"))
