"""Pipeline 1 chat_messages composite ordering index.

Revision ID: 20261203_p1_chat_message_index
Revises: 20261202_p2_schema_integrity
Create Date: 2026-12-03 11:28:00.000000
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261203_p1_chat_message_index"
down_revision: str | None = "20261202_p2_schema_integrity"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_chat_messages_session_created_id",
        "chat_messages",
        ["session_id", "created_at", "id"],
        unique=False,
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_chat_messages_session_created_id",
        table_name="chat_messages",
        if_exists=True,
    )
