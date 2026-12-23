"""收藏与共享模块的权限、查询与序列化逻辑。

权限判断集中在 build_visible_clause / require_* 中，列表、详情、搜索结果
都必须复用这里的条件，避免各接口各写一套导致越权。
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime
from typing import Any, Iterable, Optional

from fastapi import HTTPException
from sqlalchemy import case, delete, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.favorite import (
    FavoriteGroup,
    FavoriteGroupMember,
    FavoriteItem,
    FavoriteItemTag,
    FavoriteShare,
    FavoriteTag,
)
from app.models.user import User

MAX_CONTENT_LENGTH = 5000
MAX_TAGS = 10
MAX_TAG_LENGTH = 30
MAX_GROUP_NAME_LENGTH = 30
MAX_CO_MEMBERS = 200


# ── 输入规范化 ──────────────────────────────────────────────────────────────


def normalize_content(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="收藏内容不能为空")
    if len(text) > MAX_CONTENT_LENGTH:
        raise HTTPException(status_code=400, detail=f"收藏内容不能超过{MAX_CONTENT_LENGTH}字")
    return text


def normalize_tag_names(tags: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for raw in tags or []:
        name = re.sub(r"\s+", " ", str(raw or "")).strip()
        if not name:
            continue
        if len(name) > MAX_TAG_LENGTH:
            raise HTTPException(status_code=400, detail=f"单个标签不能超过{MAX_TAG_LENGTH}字")
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(name)
    if len(result) > MAX_TAGS:
        raise HTTPException(status_code=400, detail=f"最多设置{MAX_TAGS}个标签")
    return result


def normalize_group_name(value: str) -> str:
    name = re.sub(r"\s+", " ", str(value or "")).strip()
    if not name:
        raise HTTPException(status_code=400, detail="小组名称不能为空")
    if len(name) > MAX_GROUP_NAME_LENGTH:
        raise HTTPException(status_code=400, detail=f"小组名称不能超过{MAX_GROUP_NAME_LENGTH}字")
    return name


def normalize_phone(value: str) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) != 11:
        raise HTTPException(status_code=400, detail="请输入11位手机号")
    return digits


def escape_like(value: str) -> str:
    return (
        str(value or "")
        .replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if isinstance(value, datetime) else None


def _display_name(real_name: Optional[str], nickname: Optional[str], user_id: str) -> str:
    name = (real_name or nickname or "").strip()
    return name or f"用户{str(user_id or '')[:6]}"


def _mask_phone(phone: Optional[str]) -> str:
    digits = re.sub(r"\D", "", str(phone or ""))
    if len(digits) < 7:
        return ""
    return f"{digits[:3]}****{digits[-4:]}"


# ── 可见性条件 ──────────────────────────────────────────────────────────────


def _shared_exists(me: str):
    """当前用户被直接共享，或属于被共享的小组。"""
    my_group_ids = select(FavoriteGroupMember.group_id).where(
        FavoriteGroupMember.user_id == me
    )
    return exists(
        select(1)
        .select_from(FavoriteShare)
        .where(
            FavoriteShare.item_id == FavoriteItem.id,
            or_(
                FavoriteShare.user_id == me,
                FavoriteShare.group_id.in_(my_group_ids),
            ),
        )
        .correlate(FavoriteItem)
    )


def _group_share_exists(group_id: int):
    return exists(
        select(1)
        .select_from(FavoriteShare)
        .where(
            FavoriteShare.item_id == FavoriteItem.id,
            FavoriteShare.group_id == group_id,
        )
        .correlate(FavoriteItem)
    )


def build_visible_clause(me: str):
    """本人创建，或被直接共享，或共享给本人所在小组。"""
    return or_(FavoriteItem.owner_id == me, _shared_exists(me))


async def require_item_viewable(db: AsyncSession, item_id: int, me: str) -> FavoriteItem:
    stmt = select(FavoriteItem).where(
        FavoriteItem.id == item_id,
        build_visible_clause(me),
    )
    item = (await db.execute(stmt)).scalar_one_or_none()
    if not item:
        raise HTTPException(status_code=404, detail="收藏不存在或无权访问")
    return item


async def require_item_owned(db: AsyncSession, item_id: int, me: str) -> FavoriteItem:
    item = await db.get(FavoriteItem, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="收藏不存在")
    if item.owner_id != me:
        raise HTTPException(status_code=403, detail="只有创建者可以修改或删除")
    return item


# ── 小组权限 ────────────────────────────────────────────────────────────────


async def get_group_or_404(db: AsyncSession, group_id: int) -> FavoriteGroup:
    group = await db.get(FavoriteGroup, group_id)
    if not group:
        raise HTTPException(status_code=404, detail="小组不存在")
    return group


async def get_group_membership(
    db: AsyncSession, group_id: int, user_id: str
) -> Optional[FavoriteGroupMember]:
    stmt = select(FavoriteGroupMember).where(
        FavoriteGroupMember.group_id == group_id,
        FavoriteGroupMember.user_id == user_id,
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def require_group_member(
    db: AsyncSession, group_id: int, me: str
) -> tuple[FavoriteGroup, FavoriteGroupMember]:
    group = await get_group_or_404(db, group_id)
    membership = await get_group_membership(db, group_id, me)
    if not membership:
        raise HTTPException(status_code=404, detail="小组不存在或无权访问")
    return group, membership


async def require_group_owner(
    db: AsyncSession, group_id: int, me: str
) -> tuple[FavoriteGroup, FavoriteGroupMember]:
    group, membership = await require_group_member(db, group_id, me)
    if group.owner_id != me:
        raise HTTPException(status_code=403, detail="只有组长可以执行此操作")
    return group, membership


# ── 批量加载与序列化 ────────────────────────────────────────────────────────


async def load_tags_for_items(
    db: AsyncSession, item_ids: list[int]
) -> dict[int, list[dict[str, Any]]]:
    if not item_ids:
        return {}
    stmt = (
        select(FavoriteItemTag.item_id, FavoriteTag.id, FavoriteTag.name)
        .join(FavoriteTag, FavoriteTag.id == FavoriteItemTag.tag_id)
        .where(FavoriteItemTag.item_id.in_(item_ids))
        .order_by(FavoriteTag.name.asc())
    )
    rows = (await db.execute(stmt)).all()
    result: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for item_id, tag_id, name in rows:
        result[item_id].append({"id": tag_id, "name": name})
    return result


async def load_owner_map(
    db: AsyncSession, owner_ids: set[str]
) -> dict[str, dict[str, Any]]:
    if not owner_ids:
        return {}
    stmt = select(User.id, User.real_name, User.nickname, User.company).where(
        User.id.in_(owner_ids)
    )
    rows = (await db.execute(stmt)).all()
    return {
        row.id: {
            "id": row.id,
            "name": _display_name(row.real_name, row.nickname, row.id),
            "company": row.company or "",
        }
        for row in rows
    }


async def load_share_count_map(
    db: AsyncSession, item_ids: list[int]
) -> dict[int, int]:
    if not item_ids:
        return {}
    stmt = (
        select(FavoriteShare.item_id, func.count(FavoriteShare.id))
        .where(FavoriteShare.item_id.in_(item_ids))
        .group_by(FavoriteShare.item_id)
    )
    rows = (await db.execute(stmt)).all()
    return {item_id: int(count or 0) for item_id, count in rows}


def _preview(content: str, limit: int = 200) -> str:
    text = re.sub(r"\s+", " ", str(content or "")).strip()
    return text[:limit]


def _owner_payload(owner_map: dict[str, dict[str, Any]], owner_id: str) -> dict[str, Any]:
    return owner_map.get(
        owner_id,
        {
            "id": owner_id,
            "name": _display_name(None, None, owner_id),
            "company": "",
        },
    )


def serialize_favorite(
    item: FavoriteItem,
    tags: list[dict[str, Any]],
    owner: dict[str, Any],
    me: str,
    share_count: int = 0,
) -> dict[str, Any]:
    is_owner = item.owner_id == me
    return {
        "id": item.id,
        "content_preview": _preview(item.content),
        "content_length": len(item.content or ""),
        "tags": tags,
        "owner": owner,
        "is_owner": is_owner,
        "can_edit": is_owner,
        "can_delete": is_owner,
        "can_copy": True,
        "can_manage_shares": is_owner,
        "share_count": int(share_count or 0),
        "created_at": _iso(item.created_at),
        "updated_at": _iso(item.updated_at),
    }


async def load_share_targets(
    db: AsyncSession, item_id: int
) -> list[dict[str, Any]]:
    shares = (
        await db.execute(select(FavoriteShare).where(FavoriteShare.item_id == item_id))
    ).scalars().all()
    if not shares:
        return []

    group_ids = [share.group_id for share in shares if share.group_id is not None]
    user_ids = [share.user_id for share in shares if share.user_id]

    group_map: dict[int, str] = {}
    if group_ids:
        rows = (
            await db.execute(
                select(FavoriteGroup.id, FavoriteGroup.name).where(
                    FavoriteGroup.id.in_(group_ids)
                )
            )
        ).all()
        group_map = {row.id: row.name for row in rows}

    user_map: dict[str, str] = {}
    if user_ids:
        rows = (
            await db.execute(
                select(User.id, User.real_name, User.nickname).where(
                    User.id.in_(user_ids)
                )
            )
        ).all()
        user_map = {
            row.id: _display_name(row.real_name, row.nickname, row.id) for row in rows
        }

    targets: list[dict[str, Any]] = []
    for share in shares:
        if share.group_id is not None:
            targets.append(
                {
                    "target_type": "group",
                    "target_id": str(share.group_id),
                    "name": group_map.get(share.group_id, "小组"),
                }
            )
        elif share.user_id:
            targets.append(
                {
                    "target_type": "user",
                    "target_id": share.user_id,
                    "name": user_map.get(share.user_id, "同事"),
                }
            )
    return targets


async def get_favorite_detail(
    db: AsyncSession, item_id: int, me: str
) -> dict[str, Any]:
    item = await require_item_viewable(db, item_id, me)
    tags_map = await load_tags_for_items(db, [item.id])
    owner_map = await load_owner_map(db, {item.owner_id})
    share_counts = await load_share_count_map(db, [item.id])
    payload = serialize_favorite(
        item,
        tags_map.get(item.id, []),
        _owner_payload(owner_map, item.owner_id),
        me,
        share_counts.get(item.id, 0),
    )
    payload["content"] = item.content
    if item.owner_id == me:
        payload["share_targets"] = await load_share_targets(db, item.id)
    else:
        payload["share_targets"] = []
    return payload


# ── 收藏 CRUD ───────────────────────────────────────────────────────────────


async def _get_or_create_tag(db: AsyncSession, owner_id: str, name: str) -> FavoriteTag:
    stmt = select(FavoriteTag).where(
        FavoriteTag.owner_id == owner_id,
        func.lower(FavoriteTag.name) == name.casefold(),
    )
    tag = (await db.execute(stmt)).scalar_one_or_none()
    if tag:
        return tag

    tag = FavoriteTag(owner_id=owner_id, name=name)
    db.add(tag)
    await db.flush()
    return tag


async def _replace_item_tags(
    db: AsyncSession, item: FavoriteItem, tag_names: list[str], owner_id: str
) -> None:
    await db.execute(delete(FavoriteItemTag).where(FavoriteItemTag.item_id == item.id))
    for name in tag_names:
        tag = await _get_or_create_tag(db, owner_id, name)
        db.add(FavoriteItemTag(item_id=item.id, tag_id=tag.id))
    await db.flush()


async def create_favorite(
    db: AsyncSession, me: str, content: str, tags: list[str]
) -> FavoriteItem:
    item = FavoriteItem(owner_id=me, content=normalize_content(content))
    db.add(item)
    await db.flush()
    await _replace_item_tags(db, item, normalize_tag_names(tags), me)
    return item


async def update_favorite(
    db: AsyncSession,
    item_id: int,
    me: str,
    content: Optional[str],
    tags: Optional[list[str]],
) -> FavoriteItem:
    item = await require_item_owned(db, item_id, me)
    if content is not None:
        item.content = normalize_content(content)
    if tags is not None:
        await _replace_item_tags(db, item, normalize_tag_names(tags), me)
    await db.flush()
    return item


async def delete_favorite(db: AsyncSession, item_id: int, me: str) -> None:
    item = await require_item_owned(db, item_id, me)
    await db.execute(delete(FavoriteItemTag).where(FavoriteItemTag.item_id == item.id))
    await db.execute(delete(FavoriteShare).where(FavoriteShare.item_id == item.id))
    await db.delete(item)
    await db.flush()


async def list_tags(db: AsyncSession, me: str) -> list[dict[str, Any]]:
    stmt = (
        select(
            FavoriteTag.id,
            FavoriteTag.name,
            func.count(FavoriteItemTag.item_id).label("item_count"),
        )
        .join(FavoriteItemTag, FavoriteItemTag.tag_id == FavoriteTag.id)
        .join(FavoriteItem, FavoriteItem.id == FavoriteItemTag.item_id)
        .where(FavoriteTag.owner_id == me, FavoriteItem.owner_id == me)
        .group_by(FavoriteTag.id, FavoriteTag.name)
        .order_by(FavoriteTag.name.asc())
    )
    rows = (await db.execute(stmt)).all()
    return [
        {"id": row.id, "name": row.name, "item_count": int(row.item_count or 0)}
        for row in rows
    ]


async def list_favorites(
    db: AsyncSession,
    me: str,
    scope: str,
    group_id: Optional[int],
    keyword: str,
    tag_id: Optional[int],
    page: int,
    page_size: int,
) -> dict[str, Any]:
    conditions: list[Any] = []

    if scope == "group":
        if not group_id:
            raise HTTPException(status_code=400, detail="缺少小组ID")
        await require_group_member(db, group_id, me)
        conditions.append(_group_share_exists(group_id))
    elif scope == "mine":
        conditions.append(FavoriteItem.owner_id == me)
    elif scope == "shared":
        conditions.append(FavoriteItem.owner_id != me)
        conditions.append(_shared_exists(me))
    else:
        conditions.append(build_visible_clause(me))

    normalized_keyword = str(keyword or "").strip()
    if normalized_keyword:
        pattern = f"%{escape_like(normalized_keyword)}%"
        tag_match = exists(
            select(1)
            .select_from(FavoriteItemTag)
            .join(FavoriteTag, FavoriteTag.id == FavoriteItemTag.tag_id)
            .where(
                FavoriteItemTag.item_id == FavoriteItem.id,
                FavoriteTag.name.like(pattern, escape="\\"),
            )
            .correlate(FavoriteItem)
        )
        conditions.append(
            or_(
                FavoriteItem.content.like(pattern, escape="\\"),
                tag_match,
            )
        )

    if tag_id:
        conditions.append(
            exists(
                select(1)
                .select_from(FavoriteItemTag)
                .where(
                    FavoriteItemTag.item_id == FavoriteItem.id,
                    FavoriteItemTag.tag_id == tag_id,
                )
                .correlate(FavoriteItem)
            )
        )

    total = int(
        (
            await db.execute(
                select(func.count(FavoriteItem.id)).where(*conditions)
            )
        ).scalar_one()
        or 0
    )

    stmt = (
        select(FavoriteItem)
        .where(*conditions)
        .order_by(FavoriteItem.updated_at.desc(), FavoriteItem.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    items = (await db.execute(stmt)).scalars().all()
    item_ids = [item.id for item in items]
    tags_map = await load_tags_for_items(db, item_ids)
    owner_map = await load_owner_map(db, {item.owner_id for item in items})
    share_counts = await load_share_count_map(db, item_ids)

    payload = [
        serialize_favorite(
            item,
            tags_map.get(item.id, []),
            _owner_payload(owner_map, item.owner_id),
            me,
            share_counts.get(item.id, 0),
        )
        for item in items
    ]

    return {
        "items": payload,
        "total": total,
        "page": page,
        "page_size": page_size,
        "has_more": page * page_size < total,
    }


# ── 共享目标 ────────────────────────────────────────────────────────────────


async def _ensure_co_member(db: AsyncSession, me: str, target_user_id: str) -> None:
    my_group_ids = select(FavoriteGroupMember.group_id).where(
        FavoriteGroupMember.user_id == me
    )
    stmt = select(FavoriteGroupMember.id).where(
        FavoriteGroupMember.group_id.in_(my_group_ids),
        FavoriteGroupMember.user_id == target_user_id,
    )
    if not (await db.execute(stmt)).scalar_one_or_none():
        raise HTTPException(
            status_code=400,
            detail="只能共享给同组成员，或使用精确手机号指定",
        )


async def replace_favorite_shares(
    db: AsyncSession, item_id: int, me: str, targets: list[Any]
) -> list[dict[str, Any]]:
    item = await require_item_owned(db, item_id, me)
    existing_user_targets = set(
        (
            await db.execute(
                select(FavoriteShare.user_id).where(
                    FavoriteShare.item_id == item.id,
                    FavoriteShare.user_id.is_not(None),
                )
            )
        ).scalars().all()
    )

    normalized: dict[tuple[str, Any], None] = {}
    for target in targets or []:
        target_type = str(getattr(target, "target_type", "") or "").strip()
        target_id = str(getattr(target, "target_id", "") or "").strip()
        if not target_id:
            continue

        if target_type == "group":
            try:
                group_id = int(target_id)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="小组ID不合法")
            await get_group_or_404(db, group_id)
            if not await get_group_membership(db, group_id, me):
                raise HTTPException(status_code=403, detail="只能共享给你所在的小组")
            normalized[("group", group_id)] = None
        elif target_type == "user":
            if target_id == me:
                continue
            target_user = await db.get(User, target_id)
            if not target_user:
                raise HTTPException(status_code=404, detail="目标用户不存在")
            # 同组成员可直接选择；已经存在的直共享目标在编辑时允许保留。
            if target_id not in existing_user_targets:
                await _ensure_co_member(db, me, target_id)
            normalized[("user", target_id)] = None
        elif target_type == "phone":
            phone = normalize_phone(target_id)
            target_user = (
                await db.execute(select(User).where(User.phone == phone))
            ).scalar_one_or_none()
            if not target_user:
                raise HTTPException(status_code=404, detail="手机号对应的用户不存在")
            if target_user.id == me:
                continue
            normalized[("user", target_user.id)] = None
        else:
            raise HTTPException(status_code=400, detail="不支持的共享目标类型")

    await db.execute(delete(FavoriteShare).where(FavoriteShare.item_id == item.id))
    for target_type, target_id in normalized:
        if target_type == "group":
            db.add(FavoriteShare(item_id=item.id, group_id=target_id))
        else:
            db.add(FavoriteShare(item_id=item.id, user_id=target_id))
    await db.flush()
    return await load_share_targets(db, item.id)


# ── 小组 CRUD ───────────────────────────────────────────────────────────────


def _serialize_group(
    group: FavoriteGroup,
    me: str,
    role: str,
    owner_map: dict[str, dict[str, Any]],
    member_count: int,
    item_count: int,
) -> dict[str, Any]:
    return {
        "id": group.id,
        "name": group.name,
        "owner": _owner_payload(owner_map, group.owner_id),
        "my_role": role,
        "member_count": int(member_count or 0),
        "item_count": int(item_count or 0),
        "created_at": _iso(group.created_at),
        "updated_at": _iso(group.updated_at),
    }


async def create_group(
    db: AsyncSession, me: str, name: str
) -> tuple[FavoriteGroup, bool]:
    normalized_name = normalize_group_name(name)
    existing = (
        await db.execute(
            select(FavoriteGroup).where(
                FavoriteGroup.owner_id == me,
                FavoriteGroup.name == normalized_name,
            )
        )
    ).scalar_one_or_none()
    if existing:
        # 创建接口按“所有者 + 名称”做幂等：重复提交或响应丢失后的重试
        # 直接返回已有小组，避免前端反复看到“已存在同名小组”。
        return existing, True

    group = FavoriteGroup(owner_id=me, name=normalized_name)
    db.add(group)
    await db.flush()
    db.add(FavoriteGroupMember(group_id=group.id, user_id=me, role="owner"))
    await db.flush()
    return group, False


async def list_groups(db: AsyncSession, me: str) -> list[dict[str, Any]]:
    membership_rows = (
        await db.execute(
            select(FavoriteGroupMember.group_id, FavoriteGroupMember.role).where(
                FavoriteGroupMember.user_id == me
            )
        )
    ).all()
    role_map = {row.group_id: row.role for row in membership_rows}

    owned_ids = (
        await db.execute(select(FavoriteGroup.id).where(FavoriteGroup.owner_id == me))
    ).scalars().all()

    group_ids = sorted(set(role_map) | set(owned_ids))
    if not group_ids:
        return []

    groups = (
        await db.execute(
            select(FavoriteGroup)
            .where(FavoriteGroup.id.in_(group_ids))
            .order_by(FavoriteGroup.updated_at.desc(), FavoriteGroup.id.desc())
        )
    ).scalars().all()

    member_counts = {
        group_id: int(count or 0)
        for group_id, count in (
            await db.execute(
                select(FavoriteGroupMember.group_id, func.count(FavoriteGroupMember.id))
                .where(FavoriteGroupMember.group_id.in_(group_ids))
                .group_by(FavoriteGroupMember.group_id)
            )
        ).all()
    }
    item_counts = {
        group_id: int(count or 0)
        for group_id, count in (
            await db.execute(
                select(
                    FavoriteShare.group_id,
                    func.count(func.distinct(FavoriteShare.item_id)),
                )
                .where(FavoriteShare.group_id.in_(group_ids))
                .group_by(FavoriteShare.group_id)
            )
        ).all()
    }
    owner_map = await load_owner_map(db, {group.owner_id for group in groups})

    return [
        _serialize_group(
            group,
            me,
            "owner" if group.owner_id == me else role_map.get(group.id, "member"),
            owner_map,
            member_counts.get(group.id, 0),
            item_counts.get(group.id, 0),
        )
        for group in groups
    ]


async def get_group_detail(db: AsyncSession, group_id: int, me: str) -> dict[str, Any]:
    group, membership = await require_group_member(db, group_id, me)

    rows = (
        await db.execute(
            select(FavoriteGroupMember, User)
            .join(User, User.id == FavoriteGroupMember.user_id)
            .where(FavoriteGroupMember.group_id == group_id)
            .order_by(
                case((FavoriteGroupMember.role == "owner", 0), else_=1),
                User.real_name.asc(),
            )
        )
    ).all()
    members = [
        {
            "user_id": member.user_id,
            "name": _display_name(user.real_name, user.nickname, user.id),
            "company": user.company or "",
            "phone": _mask_phone(user.phone),
            "role": member.role,
            "joined_at": _iso(member.joined_at),
        }
        for member, user in rows
    ]
    item_count = int(
        (
            await db.execute(
                select(func.count(func.distinct(FavoriteShare.item_id))).where(
                    FavoriteShare.group_id == group_id
                )
            )
        ).scalar_one()
        or 0
    )
    owner_map = await load_owner_map(db, {group.owner_id})
    payload = _serialize_group(
        group,
        me,
        "owner" if group.owner_id == me else membership.role,
        owner_map,
        len(members),
        item_count,
    )
    payload["members"] = members
    return payload


async def rename_group(
    db: AsyncSession, group_id: int, me: str, name: str
) -> FavoriteGroup:
    group, _ = await require_group_owner(db, group_id, me)
    normalized_name = normalize_group_name(name)
    conflict = (
        await db.execute(
            select(FavoriteGroup.id).where(
                FavoriteGroup.owner_id == me,
                FavoriteGroup.name == normalized_name,
                FavoriteGroup.id != group.id,
            )
        )
    ).scalar_one_or_none()
    if conflict:
        raise HTTPException(status_code=400, detail="已存在同名小组")
    group.name = normalized_name
    await db.flush()
    return group


async def dissolve_group(db: AsyncSession, group_id: int, me: str) -> None:
    group, _ = await require_group_owner(db, group_id, me)
    await db.execute(delete(FavoriteShare).where(FavoriteShare.group_id == group.id))
    await db.execute(
        delete(FavoriteGroupMember).where(FavoriteGroupMember.group_id == group.id)
    )
    await db.delete(group)
    await db.flush()


async def add_group_member(
    db: AsyncSession,
    group_id: int,
    me: str,
    phone: Optional[str] = None,
    user_id: Optional[str] = None,
) -> dict[str, Any]:
    group, _ = await require_group_owner(db, group_id, me)

    if user_id:
        target_user = await db.get(User, user_id)
        if not target_user:
            raise HTTPException(status_code=404, detail="用户不存在")
    elif phone:
        normalized_phone = normalize_phone(phone)
        target_user = (
            await db.execute(select(User).where(User.phone == normalized_phone))
        ).scalar_one_or_none()
        if not target_user:
            raise HTTPException(status_code=404, detail="手机号对应的用户不存在")
    else:
        raise HTTPException(status_code=400, detail="请提供用户ID或手机号")

    if target_user.id == group.owner_id:
        raise HTTPException(status_code=400, detail="该用户已经是组长")

    existing = await get_group_membership(db, group_id, target_user.id)
    if existing:
        return {"already_member": True, "user_id": target_user.id}

    db.add(
        FavoriteGroupMember(group_id=group_id, user_id=target_user.id, role="member")
    )
    await db.flush()
    return {"already_member": False, "user_id": target_user.id}


async def search_member_candidates(
    db: AsyncSession, group_id: int, me: str, keyword: str
) -> list[dict[str, Any]]:
    """组长按姓名搜索可添加的成员，仅返回脱敏信息。"""
    await require_group_owner(db, group_id, me)

    kw = str(keyword or "").strip()
    if not kw:
        return []

    pattern = f"%{escape_like(kw)}%"
    member_ids = select(FavoriteGroupMember.user_id).where(
        FavoriteGroupMember.group_id == group_id
    )
    stmt = (
        select(User.id, User.real_name, User.nickname, User.company, User.phone)
        .where(
            or_(
                User.real_name.like(pattern, escape="\\"),
                User.nickname.like(pattern, escape="\\"),
            ),
            ~User.id.in_(member_ids),
        )
        .order_by(User.real_name.asc())
        .limit(20)
    )
    rows = (await db.execute(stmt)).all()
    return [
        {
            "user_id": row.id,
            "name": _display_name(row.real_name, row.nickname, row.id),
            "company": row.company or "",
            "phone": _mask_phone(row.phone),
        }
        for row in rows
    ]


async def remove_group_member(
    db: AsyncSession, group_id: int, me: str, target_user_id: str
) -> None:
    group, _ = await require_group_member(db, group_id, me)
    target_membership = await get_group_membership(db, group_id, target_user_id)
    if not target_membership:
        raise HTTPException(status_code=404, detail="成员不存在")
    if target_user_id == group.owner_id:
        raise HTTPException(status_code=400, detail="请先转让组长后再退出或移除")

    if group.owner_id != me and target_user_id != me:
        raise HTTPException(status_code=403, detail="只有组长可以移除其他成员")

    # 被移除/退出的成员，其共享给该组的内容一并撤销。
    owned_item_ids = select(FavoriteItem.id).where(FavoriteItem.owner_id == target_user_id)
    await db.execute(
        delete(FavoriteShare).where(
            FavoriteShare.group_id == group_id,
            FavoriteShare.item_id.in_(owned_item_ids),
        )
    )
    await db.delete(target_membership)
    await db.flush()


async def transfer_group_owner(
    db: AsyncSession, group_id: int, me: str, target_user_id: str
) -> None:
    group, my_membership = await require_group_owner(db, group_id, me)
    if target_user_id == me:
        raise HTTPException(status_code=400, detail="新组长不能是当前组长")
    target_membership = await get_group_membership(db, group_id, target_user_id)
    if not target_membership:
        raise HTTPException(status_code=404, detail="新组长必须是当前小组成员")

    conflict = (
        await db.execute(
            select(FavoriteGroup.id).where(
                FavoriteGroup.owner_id == target_user_id,
                FavoriteGroup.name == group.name,
                FavoriteGroup.id != group.id,
            )
        )
    ).scalar_one_or_none()
    if conflict:
        raise HTTPException(
            status_code=400,
            detail="新组长已有同名小组，请先修改组名再转让",
        )

    group.owner_id = target_user_id
    target_membership.role = "owner"
    my_membership.role = "member"
    await db.flush()


async def list_co_members(db: AsyncSession, me: str) -> list[dict[str, Any]]:
    my_group_ids = select(FavoriteGroupMember.group_id).where(
        FavoriteGroupMember.user_id == me
    )
    stmt = (
        select(User.id, User.real_name, User.nickname, User.company)
        .where(
            User.id.in_(
                select(FavoriteGroupMember.user_id).where(
                    FavoriteGroupMember.group_id.in_(my_group_ids),
                    FavoriteGroupMember.user_id != me,
                )
            )
        )
        .order_by(User.real_name.asc())
        .limit(MAX_CO_MEMBERS)
    )
    rows = (await db.execute(stmt)).all()
    return [
        {
            "id": row.id,
            "name": _display_name(row.real_name, row.nickname, row.id),
            "company": row.company or "",
        }
        for row in rows
    ]
