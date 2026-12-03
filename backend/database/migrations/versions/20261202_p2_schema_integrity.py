"""Pipeline 2 schema integrity: partial unique indexes, missing FKs, and performance indexes.

Revision ID: 20261202_p2_schema_integrity
Revises: 20261116_wp9_user_scoped_notifications
Create Date: 2026-12-02 17:45:00.000000
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "20261202_p2_schema_integrity"
down_revision: str | None = "20261116_wp9_user_scoped_notifications"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. F007: Replace full-table unique constraint on vector_index_metadata with partial unique index
    op.drop_constraint(
        "uq_vector_index_tenant_ver_col",
        "vector_index_metadata",
        type_="unique",
    )
    op.create_index(
        "uq_vector_index_tenant_ver_col",
        "vector_index_metadata",
        ["tenant_id", "document_version_id", "collection_name"],
        unique=True,
        postgresql_where=sa.text("is_deleted = false"),
    )

    # 2. F025: DocumentVersion uniqueness & single active vector partial unique index
    op.create_unique_constraint(
        "uq_doc_versions_doc_ver_num",
        "document_versions",
        ["document_id", "version_number"],
    )
    op.create_index(
        "uq_doc_versions_single_active",
        "document_versions",
        ["document_id"],
        unique=True,
        postgresql_where=sa.text("is_active_vector = true AND is_deleted = false"),
    )

    # 3. F044: Missing foreign keys & query indexes
    op.create_foreign_key(
        "fk_documents_latest_version_id",
        "documents",
        "document_versions",
        ["latest_version_id"],
        ["id"],
        ondelete="SET NULL",
        deferrable=True,
        initially="DEFERRED",
    )
    op.create_foreign_key(
        "fk_chunk_embeddings_document_version_id",
        "chunk_embeddings",
        "document_versions",
        ["document_version_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_failed_jobs_resolved_by_user_id",
        "failed_job_diagnostics",
        "users",
        ["resolved_by_user_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_index("ix_documents_latest_version_id", "documents", ["latest_version_id"])
    op.create_index("ix_documents_source_url", "documents", ["source_url"])
    op.create_index(
        "ix_documents_tenant_status_deleted",
        "documents",
        ["tenant_id", "status", "is_deleted"],
    )
    op.create_index("ix_processing_jobs_version_id", "processing_jobs", ["version_id"])


def downgrade() -> None:
    op.drop_index("ix_processing_jobs_version_id", table_name="processing_jobs")
    op.drop_index("ix_documents_tenant_status_deleted", table_name="documents")
    op.drop_index("ix_documents_source_url", table_name="documents")
    op.drop_index("ix_documents_latest_version_id", table_name="documents")

    op.drop_constraint("fk_failed_jobs_resolved_by_user_id", "failed_job_diagnostics", type_="foreignkey")
    op.drop_constraint("fk_chunk_embeddings_document_version_id", "chunk_embeddings", type_="foreignkey")
    op.drop_constraint("fk_documents_latest_version_id", "documents", type_="foreignkey")

    op.drop_index("uq_doc_versions_single_active", table_name="document_versions")
    op.drop_constraint("uq_doc_versions_doc_ver_num", "document_versions", type_="unique")

    op.drop_index("uq_vector_index_tenant_ver_col", table_name="vector_index_metadata")
    op.create_unique_constraint(
        "uq_vector_index_tenant_ver_col",
        "vector_index_metadata",
        ["tenant_id", "document_version_id", "collection_name"],
    )
