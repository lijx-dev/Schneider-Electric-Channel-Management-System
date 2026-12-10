"""Create favorite and sharing tables.

Revision ID: 20261209_01
Revises: 20260920_02
Create Date: 2026-12-09
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20261209_01"
down_revision = "20260920_02"
branch_labels = None
depends_on = None


def _table_exists(table_name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    return table_name in inspector.get_table_names()


def upgrade() -> None:
    if not _table_exists("favorite_items"):
        op.create_table(
            "favorite_items",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column(
                "owner_id",
                sa.String(36),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
                comment="收藏创建人",
            ),
            sa.Column("content", sa.Text, nullable=False, comment="收藏文字"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_favorite_items_owner_id", "favorite_items", ["owner_id"])
        op.create_index(
            "ix_favorite_items_owner_updated",
            "favorite_items",
            ["owner_id", "updated_at"],
        )

    if not _table_exists("favorite_tags"):
        op.create_table(
            "favorite_tags",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column(
                "owner_id",
                sa.String(36),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
                comment="标签归属人",
            ),
            sa.Column("name", sa.String(30), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("owner_id", "name", name="uq_favorite_tags_owner_name"),
        )
        op.create_index("ix_favorite_tags_owner_id", "favorite_tags", ["owner_id"])
        op.create_index("ix_favorite_tags_owner", "favorite_tags", ["owner_id"])

    if not _table_exists("favorite_item_tags"):
        op.create_table(
            "favorite_item_tags",
            sa.Column(
                "item_id",
                sa.Integer,
                sa.ForeignKey("favorite_items.id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column(
                "tag_id",
                sa.Integer,
                sa.ForeignKey("favorite_tags.id", ondelete="CASCADE"),
                primary_key=True,
            ),
        )
        op.create_index(
            "ix_favorite_item_tags_tag", "favorite_item_tags", ["tag_id", "item_id"]
        )

    if not _table_exists("favorite_groups"):
        op.create_table(
            "favorite_groups",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("name", sa.String(30), nullable=False),
            sa.Column(
                "owner_id",
                sa.String(36),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
                comment="组长",
            ),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint(
                "owner_id", "name", name="uq_favorite_groups_owner_name"
            ),
        )
        op.create_index("ix_favorite_groups_owner_id", "favorite_groups", ["owner_id"])
        op.create_index("ix_favorite_groups_owner", "favorite_groups", ["owner_id"])

    if not _table_exists("favorite_group_members"):
        op.create_table(
            "favorite_group_members",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column(
                "group_id",
                sa.Integer,
                sa.ForeignKey("favorite_groups.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "user_id",
                sa.String(36),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "role",
                sa.String(10),
                nullable=False,
                server_default="member",
                comment="owner/member",
            ),
            sa.Column(
                "joined_at",
                sa.DateTime(),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.UniqueConstraint(
                "group_id",
                "user_id",
                name="uq_favorite_group_members_group_user",
            ),
        )
        op.create_index(
            "ix_favorite_group_members_group_id",
            "favorite_group_members",
            ["group_id"],
        )
        op.create_index(
            "ix_favorite_group_members_user_id",
            "favorite_group_members",
            ["user_id"],
        )
        op.create_index(
            "ix_favorite_group_members_user",
            "favorite_group_members",
            ["user_id", "group_id"],
        )

    if not _table_exists("favorite_shares"):
        op.create_table(
            "favorite_shares",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column(
                "item_id",
                sa.Integer,
                sa.ForeignKey("favorite_items.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "group_id",
                sa.Integer,
                sa.ForeignKey("favorite_groups.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column(
                "user_id",
                sa.String(36),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.CheckConstraint(
                "(group_id IS NOT NULL AND user_id IS NULL) OR "
                "(group_id IS NULL AND user_id IS NOT NULL)",
                name="ck_favorite_shares_single_target",
            ),
            sa.UniqueConstraint(
                "item_id", "group_id", name="uq_favorite_shares_item_group"
            ),
            sa.UniqueConstraint(
                "item_id", "user_id", name="uq_favorite_shares_item_user"
            ),
        )
        op.create_index(
            "ix_favorite_shares_item_id", "favorite_shares", ["item_id"]
        )
        op.create_index(
            "ix_favorite_shares_group_id", "favorite_shares", ["group_id"]
        )
        op.create_index("ix_favorite_shares_user_id", "favorite_shares", ["user_id"])
        op.create_index("ix_favorite_shares_group", "favorite_shares", ["group_id"])
        op.create_index("ix_favorite_shares_user", "favorite_shares", ["user_id"])


def downgrade() -> None:
    if _table_exists("favorite_shares"):
        op.drop_table("favorite_shares")
    if _table_exists("favorite_group_members"):
        op.drop_table("favorite_group_members")
    if _table_exists("favorite_groups"):
        op.drop_table("favorite_groups")
    if _table_exists("favorite_item_tags"):
        op.drop_table("favorite_item_tags")
    if _table_exists("favorite_tags"):
        op.drop_table("favorite_tags")
    if _table_exists("favorite_items"):
        op.drop_table("favorite_items")
