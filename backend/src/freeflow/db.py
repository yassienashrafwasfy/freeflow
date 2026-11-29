from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    # Last dataset-version number handed out (numbers are never reused).
    version_seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class LabelClass(Base):
    __tablename__ = "label_classes"
    __table_args__ = (
        UniqueConstraint("project_id", "name"),
        # Serves ORDER BY position and the delete-class renumbering UPDATE.
        Index("ix_label_classes_project_id_position", "project_id", "position"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(100))
    color: Mapped[str] = mapped_column(String(7))
    position: Mapped[int] = mapped_column(Integer)


class ImageRow(Base):
    __tablename__ = "images"
    # Ordered scan of a project's images (list/export ORDER BY id) without a sort.
    __table_args__ = (
        Index("ix_images_project_id_id", "project_id", "id"),
        # Duplicate detection on import: "which of these hashes does the project have?"
        Index("ix_images_project_id_content_hash", "project_id", "content_hash"),
        # The thumbnail worker's queue: only rows still waiting are indexed.
        Index(
            "ix_images_thumbnail_pending",
            "id",
            postgresql_where=text("thumbnail_status = 'pending'"),
        ),
        CheckConstraint("split IN ('train', 'val', 'test')", name="ck_images_split"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE")
    )
    filename: Mapped[str] = mapped_column(String(255))
    storage_key: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    # Hex SHA-256 of the stored bytes. NULL for rows that predate the column until
    # ``scripts/backfill-hashes.sh`` has run; duplicate checks skip NULLs.
    content_hash: Mapped[str | None] = mapped_column(String(64), default=None)
    # pending -> ready | failed. The thumbnail lives at ``thumbnail_key(storage_key)``.
    thumbnail_status: Mapped[str] = mapped_column(
        String(10), default="pending", server_default="pending"
    )
    # train | val | test, or NULL while unassigned (see dataset versions).
    split: Mapped[str | None] = mapped_column(String(5), default=None)
    annotations: Mapped[list[AnnotationRow]] = relationship(
        back_populates="image",
        cascade="all, delete-orphan",
        order_by="AnnotationRow.id",
    )


class ImageUpload(Base):
    """One file of a presigned upload: from "URL issued" to its recorded outcome."""

    __tablename__ = "image_uploads"
    __table_args__ = (
        # Pending-count per project, and the project -> uploads cascade.
        Index("ix_image_uploads_project_id_state", "project_id", "state"),
        # Garbage collection walks the oldest sessions first.
        Index("ix_image_uploads_created_at_id", "created_at", "id"),
        # ON DELETE SET NULL target when an image goes away.
        Index("ix_image_uploads_image_id", "image_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE")
    )
    filename: Mapped[str] = mapped_column(String(255))
    storage_key: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    size: Mapped[int] = mapped_column(BigInteger)  # bytes the client declared
    # pending -> ready | duplicate | failed
    state: Mapped[str] = mapped_column(
        String(10), default="pending", server_default="pending"
    )
    error: Mapped[str | None] = mapped_column(String(500), default=None)
    # The new image when ready, the already-stored one when duplicate.
    image_id: Mapped[int | None] = mapped_column(
        ForeignKey("images.id", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class AnnotationRow(Base):
    __tablename__ = "annotations"
    __table_args__ = (
        # (image_id, id): ordered per-image reads, index-only counts, cascade delete.
        Index("ix_annotations_image_id_id", "image_id", "id"),
        # FK cascade target when a label class is deleted (was a seq scan).
        Index("ix_annotations_class_id", "class_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    image_id: Mapped[int] = mapped_column(ForeignKey("images.id", ondelete="CASCADE"))
    class_id: Mapped[int] = mapped_column(
        ForeignKey("label_classes.id", ondelete="CASCADE")
    )
    x: Mapped[float] = mapped_column(Float)
    y: Mapped[float] = mapped_column(Float)
    w: Mapped[float] = mapped_column(Float)
    h: Mapped[float] = mapped_column(Float)
    image: Mapped[ImageRow] = relationship(back_populates="annotations")


class DatasetVersion(Base):
    """A frozen snapshot of a project: sources, classes, config and built outputs."""

    __tablename__ = "dataset_versions"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "number", name="uq_dataset_versions_project_number"
        ),
        CheckConstraint(
            "status IN ('pending', 'running', 'ready', 'failed')",
            name="ck_dataset_versions_status",
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE")
    )
    number: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(10), default="pending")
    # The validated request (VersionConfig) with the seed filled in.
    config: Mapped[dict[str, Any]] = mapped_column(JSONB)
    stats: Mapped[dict[str, Any] | None] = mapped_column(JSONB, default=None)
    progress_done: Mapped[int] = mapped_column(Integer, default=0)
    progress_total: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )


class VersionClass(Base):
    """A label class as it was when the version was created."""

    __tablename__ = "version_classes"
    __table_args__ = (UniqueConstraint("version_id", "position"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    version_id: Mapped[int] = mapped_column(
        ForeignKey("dataset_versions.id", ondelete="CASCADE")
    )
    name: Mapped[str] = mapped_column(String(100))
    color: Mapped[str] = mapped_column(String(7))
    position: Mapped[int] = mapped_column(Integer)


class VersionSource(Base):
    """One project image frozen at version creation (what the worker builds from)."""

    __tablename__ = "version_sources"
    __table_args__ = (Index("ix_version_sources_version_id_id", "version_id", "id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    version_id: Mapped[int] = mapped_column(
        ForeignKey("dataset_versions.id", ondelete="CASCADE")
    )
    # No foreign key on purpose: deleting a live image must not touch a version.
    source_image_id: Mapped[int] = mapped_column(Integer)
    split: Mapped[str] = mapped_column(String(5))
    filename: Mapped[str] = mapped_column(String(255))
    storage_key: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    # [[class position, x, y, w, h], ...] in source pixels, in annotation id order.
    boxes: Mapped[list[list[float]]] = mapped_column(JSONB)


class VersionImage(Base):
    """An output image of a version (preprocessed original or augmented copy)."""

    __tablename__ = "version_images"
    __table_args__ = (
        Index("ix_version_images_version_id_id", "version_id", "id"),
        Index("ix_version_images_source_id", "source_id"),
        # One stored object per output; makes a half-applied retry a loud error.
        Index(
            "uq_version_images_version_id_storage_key",
            "version_id",
            "storage_key",
            unique=True,
        ),
        CheckConstraint(
            "origin IN ('original', 'augmented', 'mosaic')",
            name="ck_version_images_origin",
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    version_id: Mapped[int] = mapped_column(
        ForeignKey("dataset_versions.id", ondelete="CASCADE")
    )
    source_id: Mapped[int] = mapped_column(
        ForeignKey("version_sources.id", ondelete="CASCADE")
    )
    split: Mapped[str] = mapped_column(String(5))
    origin: Mapped[str] = mapped_column(String(10))
    filename: Mapped[str] = mapped_column(String(255))
    storage_key: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    content_hash: Mapped[str] = mapped_column(String(64))
    # How an augmented image was made: {"copy": 1, "transforms": [...], ...}.
    augmentation: Mapped[dict[str, Any] | None] = mapped_column(JSONB, default=None)


class VersionAnnotation(Base):
    __tablename__ = "version_annotations"
    __table_args__ = (
        Index("ix_version_annotations_image_id_id", "version_image_id", "id"),
        Index("ix_version_annotations_class_id", "class_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    version_image_id: Mapped[int] = mapped_column(
        ForeignKey("version_images.id", ondelete="CASCADE")
    )
    class_id: Mapped[int] = mapped_column(
        ForeignKey("version_classes.id", ondelete="CASCADE")
    )
    x: Mapped[float] = mapped_column(Float)
    y: Mapped[float] = mapped_column(Float)
    w: Mapped[float] = mapped_column(Float)
    h: Mapped[float] = mapped_column(Float)


class Job(Base):
    """Postgres-backed work queue; workers claim rows with FOR UPDATE SKIP LOCKED."""

    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_version_id", "version_id"),
        Index("ix_jobs_status_run_after", "status", "run_after"),
        CheckConstraint(
            "status IN ('queued', 'running', 'done', 'failed')", name="ck_jobs_status"
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(30))
    version_id: Mapped[int] = mapped_column(
        ForeignKey("dataset_versions.id", ondelete="CASCADE")
    )
    status: Mapped[str] = mapped_column(String(10), default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer)
    run_after: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    locked_by: Mapped[str | None] = mapped_column(String(100), default=None)
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    last_error: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )


class Database:
    def __init__(
        self,
        url: str,
        pool_size: int = 10,
        max_overflow: int = 10,
        pool_recycle: int = 1800,
    ) -> None:
        # One engine (and therefore one connection pool) per app.
        self.engine = create_async_engine(
            url,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_pre_ping=True,
            pool_recycle=pool_recycle,
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def reset(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)

    async def create_all(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def dispose(self) -> None:
        await self.engine.dispose()
