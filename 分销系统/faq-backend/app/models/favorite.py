"""收藏与共享模块的数据模型。"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin


class FavoriteItem(Base, TimestampMixin):
    """用户收藏的文字内容。默认不写共享关系即为仅自己可见。"""

    __tablename__ = "favorite_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)

    __table_args__ = (
        Index("ix_favorite_items_owner_updated", "owner_id", "updated_at"),
    )


class FavoriteTag(Base, TimestampMixin):
    """用户私有标签。"""

    __tablename__ = "favorite_tags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    owner_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(30), nullable=False)

    __table_args__ = (
        UniqueConstraint("owner_id", "name", name="uq_favorite_tags_owner_name"),
        Index("ix_favorite_tags_owner", "owner_id"),
    )


class FavoriteItemTag(Base):
    """收藏内容与标签的多对多关系。"""

    __tablename__ = "favorite_item_tags"

    item_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("favorite_items.id", ondelete="CASCADE"),
        primary_key=True,
    )
    tag_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("favorite_tags.id", ondelete="CASCADE"),
        primary_key=True,
    )

    __table_args__ = (
        Index("ix_favorite_item_tags_tag", "tag_id", "item_id"),
    )


class FavoriteGroup(Base, TimestampMixin):
    """共享收藏小组。"""

    __tablename__ = "favorite_groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(30), nullable=False)
    owner_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    __table_args__ = (
        UniqueConstraint("owner_id", "name", name="uq_favorite_groups_owner_name"),
        Index("ix_favorite_groups_owner", "owner_id"),
    )


class FavoriteGroupMember(Base):
    """小组成员。组长也在成员表中，role=owner。"""

    __tablename__ = "favorite_group_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("favorite_groups.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role: Mapped[str] = mapped_column(String(10), nullable=False, default="member")
    joined_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=func.now(),
        server_default=func.now(),
    )

    __table_args__ = (
        UniqueConstraint("group_id", "user_id", name="uq_favorite_group_members_group_user"),
        Index("ix_favorite_group_members_user", "user_id", "group_id"),
    )


class FavoriteShare(Base):
    """收藏的共享关系。group_id 与 user_id 有且只有一个非空。"""

    __tablename__ = "favorite_shares"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    item_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("favorite_items.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    group_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("favorite_groups.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    user_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        default=func.now(),
        server_default=func.now(),
    )

    __table_args__ = (
        CheckConstraint(
            "(group_id IS NOT NULL AND user_id IS NULL) OR "
            "(group_id IS NULL AND user_id IS NOT NULL)",
            name="ck_favorite_shares_single_target",
        ),
        UniqueConstraint("item_id", "group_id", name="uq_favorite_shares_item_group"),
        UniqueConstraint("item_id", "user_id", name="uq_favorite_shares_item_user"),
        Index("ix_favorite_shares_group", "group_id"),
        Index("ix_favorite_shares_user", "user_id"),
    )
