from __future__ import annotations

import datetime  # noqa: TC003
from typing import TYPE_CHECKING, Any
import uuid  # noqa: TC003

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.document.models.status import DocumentStatus
from backend.models.base import BaseModel

if TYPE_CHECKING:
    from backend.document.models.storage_object import StorageObject


class Document(BaseModel):
    """Aggregate root for a logical document within a tenant namespace."""

    __tablename__ = "documents"
    __table_args__ = (
        Index(
            "ix_documents_tenant_status_deleted",
            "tenant_id",
            "status",
            "is_deleted",
        ),
    )

    tenant_id: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        String(50), index=True, default=DocumentStatus.PENDING, nullable=False
    )
    latest_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "document_versions.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_documents_latest_version_id",
            deferrable=True,
            initially="DEFERRED",
        ),
        index=True,
        nullable=True,
    )
    word_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    page_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    language: Mapped[str | None] = mapped_column(String(50), nullable=True)
    relative_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    folder_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("folders.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    user_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSONB(none_as_null=True), default=dict, server_default='{}', nullable=False
    )
    # D4 Knowledge Source & Remote Ingestion attributes
    source_type: Mapped[str] = mapped_column(
        String(50), default="file_upload", server_default="file_upload", index=True, nullable=False
    )
    source_url: Mapped[str | None] = mapped_column(String(2048), index=True, nullable=True)
    canonical_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    final_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    last_fetched_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    archived_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    archived_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    versions: Mapped[list[DocumentVersion]] = relationship(
        "DocumentVersion",
        back_populates="document",
        foreign_keys="[DocumentVersion.document_id]",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<Document(id={self.id}, filename='{self.filename}', status='{self.status}')>"


class DocumentVersion(BaseModel):
    """Immutable version artifact of a document."""

    __tablename__ = "document_versions"
    __table_args__ = (
        UniqueConstraint(
            "document_id",
            "version_number",
            name="uq_doc_versions_doc_ver_num",
        ),
        Index(
            "uq_doc_versions_single_active",
            "document_id",
            unique=True,
            postgresql_where=text("is_active_vector = true AND is_deleted = false"),
        ),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    version_number: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    storage_object_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("storage_objects.id"), nullable=False
    )
    content_hash: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    extracted_text_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    is_active_vector: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False
    )
    requires_ocr: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    ocr_languages: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)

    document: Mapped[Document] = relationship(
        "Document",
        back_populates="versions",
        foreign_keys=[document_id],
    )
    storage_object: Mapped[StorageObject] = relationship("StorageObject")

    def __repr__(self) -> str:
        return f"<DocumentVersion(id={self.id}, document_id={self.document_id}, v={self.version_number})>"
