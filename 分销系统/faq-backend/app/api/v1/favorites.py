"""收藏与共享 API。"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import enforce_rate_limit, get_current_user_id
from app.core.config import settings
from app.core.logging import get_logger
from app.db.session import get_db
from app.models.user import User
from app.schemas.favorite import (
    FavoriteCreate,
    FavoriteUpdate,
    GroupCreate,
    GroupUpdate,
    MemberAdd,
    OwnerTransfer,
    ShareUpdate,
)
from app.services.favorites import (
    add_group_member,
    create_favorite,
    create_group,
    delete_favorite,
    dissolve_group,
    get_favorite_detail,
    get_group_detail,
    list_co_members,
    list_favorites,
    list_groups,
    list_tags,
    remove_group_member,
    rename_group,
    replace_favorite_shares,
    search_member_candidates,
    transfer_group_owner,
    update_favorite,
)
from app.services.wechat import check_text_security

logger = get_logger(__name__)
router = APIRouter(tags=["收藏与共享"])


async def _ensure_content_safe(
    db: AsyncSession,
    user_id: str,
    content: Optional[str],
    tags: Optional[list[str]] = None,
) -> None:
    """保存前调用微信内容安全检测。检测服务异常时放行并记录日志。"""
    if not settings.FAVORITES_CONTENT_CHECK_ENABLED:
        return

    text = str(content or "").strip()
    if tags:
        text = f"{text}\n{' '.join(str(tag) for tag in tags)}".strip()
    if not text:
        return

    user = await db.get(User, user_id)
    if not user or not user.openid:
        return

    try:
        result = await check_text_security(user.openid, text)
    except Exception as exc:  # 内容安全接口异常不阻断正常保存
        logger.warning(
            f"favorites_content_check_failed user_id={user_id[:8]} error={str(exc)}"
        )
        return

    if (result or {}).get("suggest") in ("risky", "review"):
        raise HTTPException(status_code=400, detail="内容包含敏感信息，请修改后再保存")


# ── 收藏 ────────────────────────────────────────────────────────────────────


@router.get("/favorites")
async def list_favorites_api(
    scope: str = Query("all", pattern="^(all|mine|shared|group)$"),
    group_id: Optional[int] = Query(None, ge=1),
    keyword: str = Query("", max_length=50),
    tag_id: Optional[int] = Query(None, ge=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
    current_user_id: str = Depends(get_current_user_id),
) -> dict:
    enforce_rate_limit("favorites_search", current_user_id, limit=120, window_seconds=60)
    data = await list_favorites(
        db,
        current_user_id,
        scope,
        group_id,
        keyword,
        tag_id,
        page,
        page_size,
    )
    return {"code": 0, "data": data}


@router.get("/favorites/tags")
async def list_favorite_tags_api(
    db: AsyncSession = Depends(get_db),
    current_user_id: str = Depends(get_current_user_id),
) -> dict:
    items = await list_tags(db, current_user_id)
    return {"code": 0, "data": {"items": items}}


@router.post("/favorites")
async def create_favorite_api(
    body: FavoriteCreate,
    db: AsyncSession = Depends(get_db),
    current_user_id: str = Depends(get_current_user_id),
) -> dict:
    enforce_rate_limit("favorites_write", current_user_id, limit=30, window_seconds=60)
    await _ensure_content_safe(db, current_user_id, body.content, body.tags)
    item = await create_favorite(db, current_user_id, body.content, body.tags)
    await db.commit()
    data = await get_favorite_detail(db, item.id, current_user_id)
    return {"code": 0, "data": data}


@router.get("/favorites/{item_id}")
async def get_favorite_api(
    item_id: int,
    db: AsyncSession = Depends(get_db),
    current_user_id: str = Depends(get_current_user_id),
) -> dict:
    data = await get_favorite_detail(db, item_id, current_user_id)
    return {"code": 0, "data": data}


@router.put("/favorites/{item_id}")
async def update_favorite_api(
    item_id: int,
    body: FavoriteUpdate,
    db: AsyncSession = Depends(get_db),
    current_user_id: str = Depends(get_current_user_id),
) -> dict:
    enforce_rate_limit("favorites_write", current_user_id, limit=30, window_seconds=60)
    await _ensure_content_safe(db, current_user_id, body.content, body.tags)
    await update_favorite(
        db,
        item_id,
        current_user_id,
        body.content,
        body.tags,
    )
    await db.commit()
    data = await get_favorite_detail(db, item_id, current_user_id)
    return {"code": 0, "data": data}


@router.delete("/favorites/{item_id}")
async def delete_favorite_api(
    item_id: int,
    db: AsyncSession = Depends(get_db),
    current_user_id: str = Depends(get_current_user_id),
) -> dict:
    enforce_rate_limit("favorites_write", current_user_id, limit=30, window_seconds=60)
    await delete_favorite(db, item_id, current_user_id)
    await db.commit()
    return {"code": 0, "data": {"deleted": True}}


@router.put("/favorites/{item_id}/shares")
async def replace_favorite_shares_api(
    item_id: int,
    body: ShareUpdate,
    db: AsyncSession = Depends(get_db),
    current_user_id: str = Depends(get_current_user_id),
) -> dict:
    enforce_rate_limit("favorites_share", current_user_id, limit=30, window_seconds=60)
    await replace_favorite_shares(db, item_id, current_user_id, body.targets)
    await db.commit()
    data = await get_favorite_detail(db, item_id, current_user_id)
    return {"code": 0, "data": data}


# ── 共享小组 ────────────────────────────────────────────────────────────────


@router.get("/favorite-groups")
async def list_favorite_groups_api(
    db: AsyncSession = Depends(get_db),
    current_user_id: str = Depends(get_current_user_id),
) -> dict:
    items = await list_groups(db, current_user_id)
    return {"code": 0, "data": {"items": items}}


@router.get("/favorite-groups/co-members")
async def list_co_members_api(
    db: AsyncSession = Depends(get_db),
    current_user_id: str = Depends(get_current_user_id),
) -> dict:
    items = await list_co_members(db, current_user_id)
    return {"code": 0, "data": {"items": items}}


@router.post("/favorite-groups")
async def create_favorite_group_api(
    body: GroupCreate,
    db: AsyncSession = Depends(get_db),
    current_user_id: str = Depends(get_current_user_id),
) -> dict:
    enforce_rate_limit("favorites_group", current_user_id, limit=10, window_seconds=60)
    group, already_exists = await create_group(db, current_user_id, body.name)
    await db.commit()
    data = await get_group_detail(db, group.id, current_user_id)
    data["already_exists"] = already_exists
    return {"code": 0, "data": data}


@router.get("/favorite-groups/{group_id}/member-candidates")
async def search_favorite_group_member_candidates_api(
    group_id: int,
    keyword: str = Query("", max_length=30),
    db: AsyncSession = Depends(get_db),
    current_user_id: str = Depends(get_current_user_id),
) -> dict:
    enforce_rate_limit(
        "favorites_member_search", current_user_id, limit=60, window_seconds=60
    )
    items = await search_member_candidates(db, group_id, current_user_id, keyword)
    return {"code": 0, "data": {"items": items}}


@router.get("/favorite-groups/{group_id}")
async def get_favorite_group_api(
    group_id: int,
    db: AsyncSession = Depends(get_db),
    current_user_id: str = Depends(get_current_user_id),
) -> dict:
    data = await get_group_detail(db, group_id, current_user_id)
    return {"code": 0, "data": data}


@router.put("/favorite-groups/{group_id}")
async def rename_favorite_group_api(
    group_id: int,
    body: GroupUpdate,
    db: AsyncSession = Depends(get_db),
    current_user_id: str = Depends(get_current_user_id),
) -> dict:
    enforce_rate_limit("favorites_group", current_user_id, limit=10, window_seconds=60)
    await rename_group(db, group_id, current_user_id, body.name)
    await db.commit()
    data = await get_group_detail(db, group_id, current_user_id)
    return {"code": 0, "data": data}


@router.delete("/favorite-groups/{group_id}")
async def dissolve_favorite_group_api(
    group_id: int,
    db: AsyncSession = Depends(get_db),
    current_user_id: str = Depends(get_current_user_id),
) -> dict:
    enforce_rate_limit("favorites_group", current_user_id, limit=10, window_seconds=60)
    await dissolve_group(db, group_id, current_user_id)
    await db.commit()
    return {"code": 0, "data": {"deleted": True}}


@router.post("/favorite-groups/{group_id}/members")
async def add_favorite_group_member_api(
    group_id: int,
    body: MemberAdd,
    db: AsyncSession = Depends(get_db),
    current_user_id: str = Depends(get_current_user_id),
) -> dict:
    enforce_rate_limit("favorites_member", current_user_id, limit=20, window_seconds=60)
    result = await add_group_member(
        db, group_id, current_user_id, phone=body.phone, user_id=body.user_id
    )
    await db.commit()
    return {"code": 0, "data": result}


@router.delete("/favorite-groups/{group_id}/members/{user_id}")
async def remove_favorite_group_member_api(
    group_id: int,
    user_id: str,
    db: AsyncSession = Depends(get_db),
    current_user_id: str = Depends(get_current_user_id),
) -> dict:
    enforce_rate_limit("favorites_member", current_user_id, limit=20, window_seconds=60)
    await remove_group_member(db, group_id, current_user_id, user_id)
    await db.commit()
    return {"code": 0, "data": {"removed": True}}


@router.put("/favorite-groups/{group_id}/owner")
async def transfer_favorite_group_owner_api(
    group_id: int,
    body: OwnerTransfer,
    db: AsyncSession = Depends(get_db),
    current_user_id: str = Depends(get_current_user_id),
) -> dict:
    enforce_rate_limit("favorites_group", current_user_id, limit=10, window_seconds=60)
    await transfer_group_owner(db, group_id, current_user_id, body.user_id)
    await db.commit()
    data = await get_group_detail(db, group_id, current_user_id)
    return {"code": 0, "data": data}
