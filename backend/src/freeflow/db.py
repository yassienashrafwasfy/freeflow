from __future__ import annotations

from sqlalchemy import Float, ForeignKey, Index, Integer, String, UniqueConstraint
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
    annotations: Mapped[list[AnnotationRow]] = relationship(
        back_populates="image",
        cascade="all, delete-orphan",
        order_by="AnnotationRow.id",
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
