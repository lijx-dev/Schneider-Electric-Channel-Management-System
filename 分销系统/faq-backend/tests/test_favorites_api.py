"""收藏与共享模块的权限、搜索与生命周期回归测试。"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import app.api.v1.favorites as favorites_api
from app.core.security import create_access_token
from app.models.user import User


@pytest.fixture(autouse=True)
def _disable_content_check(monkeypatch):
    async def _pass(_openid: str, _content: str) -> dict:
        return {"suggest": "pass", "label": 100}

    monkeypatch.setattr(favorites_api, "check_text_security", _pass)


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def create_user(
    test_db: async_sessionmaker[AsyncSession],
    user_id: str,
    name: str,
    phone: str,
) -> tuple[User, str]:
    async with test_db() as session:
        user = User(
            id=user_id,
            openid=f"openid-{user_id}",
            nickname=name,
            real_name=name,
            phone=phone,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
    return user, create_access_token(user.id)


async def create_group(client: AsyncClient, token: str, name: str) -> dict:
    response = await client.post(
        "/api/favorite-groups", json={"name": name}, headers=auth(token)
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def add_member(
    client: AsyncClient, token: str, group_id: int, phone: str
) -> dict:
    response = await client.post(
        f"/api/favorite-groups/{group_id}/members",
        json={"phone": phone},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def create_item(
    client: AsyncClient, token: str, content: str, tags: list[str] | None = None
) -> dict:
    response = await client.post(
        "/api/favorites",
        json={"content": content, "tags": tags or []},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def share_item(
    client: AsyncClient, token: str, item_id: int, targets: list[dict]
) -> dict:
    response = await client.put(
        f"/api/favorites/{item_id}/shares",
        json={"targets": targets},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def search(
    client: AsyncClient, token: str, keyword: str = "", scope: str = "all"
) -> dict:
    response = await client.get(
        "/api/favorites",
        params={"scope": scope, "keyword": keyword, "page": 1, "page_size": 20},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


@pytest.mark.asyncio
async def test_a_b_c_d_e_group_visibility_and_search(
    client: AsyncClient,
    test_db: async_sessionmaker[AsyncSession],
):
    a, a_token = await create_user(test_db, "fav-a", "A", "13800000001")
    b, b_token = await create_user(test_db, "fav-b", "B", "13800000002")
    c, c_token = await create_user(test_db, "fav-c", "C", "13800000003")
    d, d_token = await create_user(test_db, "fav-d", "D", "13800000004")
    e, e_token = await create_user(test_db, "fav-e", "E", "13800000005")

    group = await create_group(client, a_token, "母线小组")
    group_id = group["id"]
    await add_member(client, a_token, group_id, b.phone)
    await add_member(client, a_token, group_id, d.phone)
    await add_member(client, a_token, group_id, e.phone)

    private_item = await create_item(client, a_token, "A的私人收藏 秘密")
    group_item = await create_item(
        client, a_token, "A共享的母线价格", tags=["母线", "价格"]
    )
    direct_item = await create_item(client, a_token, "A直接共享给B")

    await share_item(
        client,
        a_token,
        group_item["id"],
        [{"target_type": "group", "target_id": str(group_id)}],
    )
    await share_item(
        client,
        a_token,
        direct_item["id"],
        [{"target_type": "user", "target_id": b.id}],
    )

    b_result = await search(client, b_token, keyword="A")
    b_ids = {item["id"] for item in b_result["items"]}
    assert private_item["id"] not in b_ids
    assert group_item["id"] in b_ids
    assert direct_item["id"] in b_ids

    d_result = await search(client, d_token, keyword="母线")
    assert [item["id"] for item in d_result["items"]] == [group_item["id"]]

    c_result = await search(client, c_token, keyword="母线")
    assert c_result["items"] == []

    a_private = await search(client, a_token, keyword="秘密", scope="mine")
    assert [item["id"] for item in a_private["items"]] == [private_item["id"]]

    # B 不能查看 A 的私有内容
    response = await client.get(
        f"/api/favorites/{private_item['id']}", headers=auth(b_token)
    )
    assert response.status_code == 404

    # B 能查看共享内容，但不能编辑/删除
    detail = await client.get(
        f"/api/favorites/{group_item['id']}", headers=auth(b_token)
    )
    assert detail.status_code == 200
    assert detail.json()["data"]["content"] == "A共享的母线价格"
    assert detail.json()["data"]["can_copy"] is True

    edit_response = await client.put(
        f"/api/favorites/{group_item['id']}",
        json={"content": "B试图修改"},
        headers=auth(b_token),
    )
    assert edit_response.status_code == 403

    delete_response = await client.delete(
        f"/api/favorites/{group_item['id']}", headers=auth(b_token)
    )
    assert delete_response.status_code == 403

    # C 不是组成员，不能查看组详情
    group_response = await client.get(
        f"/api/favorite-groups/{group_id}", headers=auth(c_token)
    )
    assert group_response.status_code == 404


@pytest.mark.asyncio
async def test_edit_visible_latest_and_revoke_immediately(
    client: AsyncClient,
    test_db: async_sessionmaker[AsyncSession],
):
    a, a_token = await create_user(test_db, "fav-a2", "A2", "13800000011")
    b, b_token = await create_user(test_db, "fav-b2", "B2", "13800000012")

    group = await create_group(client, a_token, "编辑测试组")
    group_id = group["id"]
    await add_member(client, a_token, group_id, b.phone)

    item = await create_item(client, a_token, "共享内容 v1")
    await share_item(
        client,
        a_token,
        item["id"],
        [{"target_type": "group", "target_id": str(group_id)}],
    )

    detail = await client.get(f"/api/favorites/{item['id']}", headers=auth(b_token))
    assert detail.json()["data"]["content"] == "共享内容 v1"

    update = await client.put(
        f"/api/favorites/{item['id']}",
        json={"content": "共享内容 v2"},
        headers=auth(a_token),
    )
    assert update.status_code == 200

    detail = await client.get(f"/api/favorites/{item['id']}", headers=auth(b_token))
    assert detail.json()["data"]["content"] == "共享内容 v2"

    # 取消共享后立即失效
    await share_item(client, a_token, item["id"], [])
    after_revoke = await search(client, b_token, keyword="v2")
    assert after_revoke["items"] == []
    gone = await client.get(f"/api/favorites/{item['id']}", headers=auth(b_token))
    assert gone.status_code == 404


@pytest.mark.asyncio
async def test_phone_share_and_remove_member_revokes_group_shares(
    client: AsyncClient,
    test_db: async_sessionmaker[AsyncSession],
):
    a, a_token = await create_user(test_db, "fav-a3", "A3", "13800000021")
    b, b_token = await create_user(test_db, "fav-b3", "B3", "13800000022")
    c, c_token = await create_user(test_db, "fav-c3", "C3", "13800000023")

    group = await create_group(client, a_token, "移除测试组")
    group_id = group["id"]
    await add_member(client, a_token, group_id, b.phone)

    group_item = await create_item(client, a_token, "组内内容")
    await share_item(
        client,
        a_token,
        group_item["id"],
        [{"target_type": "group", "target_id": str(group_id)}],
    )

    phone_item = await create_item(client, a_token, "手机号直共享")
    await share_item(
        client,
        a_token,
        phone_item["id"],
        [{"target_type": "phone", "target_id": c.phone}],
    )

    c_phone_search = await search(client, c_token, keyword="手机号")
    assert [item["id"] for item in c_phone_search["items"]] == [phone_item["id"]]
    c_group_search = await search(client, c_token, keyword="组内")
    assert c_group_search["items"] == []

    b_item = await create_item(client, b_token, "B的内容")
    await share_item(
        client,
        b_token,
        b_item["id"],
        [{"target_type": "group", "target_id": str(group_id)}],
    )
    a_search = await search(client, a_token, keyword="B的内容")
    assert [item["id"] for item in a_search["items"]] == [b_item["id"]]

    removed = await client.delete(
        f"/api/favorite-groups/{group_id}/members/{b.id}", headers=auth(a_token)
    )
    assert removed.status_code == 200

    # B 被移除后，其组内共享立即撤销，组也不再可见
    a_after = await search(client, a_token, keyword="B的内容")
    assert a_after["items"] == []
    b_group = await client.get(
        f"/api/favorite-groups/{group_id}", headers=auth(b_token)
    )
    assert b_group.status_code == 404
    b_own = await client.get(f"/api/favorites/{b_item['id']}", headers=auth(b_token))
    assert b_own.status_code == 200

    # 直接共享给 C 不受 B 被移除影响
    c_after = await search(client, c_token, keyword="手机号")
    assert [item["id"] for item in c_after["items"]] == [phone_item["id"]]


@pytest.mark.asyncio
async def test_transfer_group_owner(
    client: AsyncClient,
    test_db: async_sessionmaker[AsyncSession],
):
    a, a_token = await create_user(test_db, "fav-a4", "A4", "13800000031")
    b, b_token = await create_user(test_db, "fav-b4", "B4", "13800000032")
    c, c_token = await create_user(test_db, "fav-c4", "C4", "13800000033")

    group = await create_group(client, a_token, "转让测试组")
    group_id = group["id"]
    await add_member(client, a_token, group_id, b.phone)

    transfer = await client.put(
        f"/api/favorite-groups/{group_id}/owner",
        json={"user_id": b.id},
        headers=auth(a_token),
    )
    assert transfer.status_code == 200, transfer.text
    transferred = transfer.json()["data"]
    assert transferred["owner"]["id"] == b.id
    assert transferred["my_role"] == "member"

    # 原组长不能再管理
    denied = await client.post(
        f"/api/favorite-groups/{group_id}/members",
        json={"phone": c.phone},
        headers=auth(a_token),
    )
    assert denied.status_code == 403

    # 新组长可以添加成员、改名
    await add_member(client, b_token, group_id, c.phone)
    rename = await client.put(
        f"/api/favorite-groups/{group_id}",
        json={"name": "转让后的组名"},
        headers=auth(b_token),
    )
    assert rename.status_code == 200
    assert rename.json()["data"]["name"] == "转让后的组名"

    # 原组长现在是普通成员，可以退出
    leave = await client.delete(
        f"/api/favorite-groups/{group_id}/members/{a.id}", headers=auth(a_token)
    )
    assert leave.status_code == 200
    a_group = await client.get(
        f"/api/favorite-groups/{group_id}", headers=auth(a_token)
    )
    assert a_group.status_code == 404

    # 组长不能移除自己，只能解散
    self_remove = await client.delete(
        f"/api/favorite-groups/{group_id}/members/{b.id}", headers=auth(b_token)
    )
    assert self_remove.status_code == 400

    dissolve = await client.delete(
        f"/api/favorite-groups/{group_id}", headers=auth(b_token)
    )
    assert dissolve.status_code == 200
    gone = await client.get(f"/api/favorite-groups/{group_id}", headers=auth(b_token))
    assert gone.status_code == 404


@pytest.mark.asyncio
async def test_tag_search_filter_and_pagination(
    client: AsyncClient,
    test_db: async_sessionmaker[AsyncSession],
):
    a, a_token = await create_user(test_db, "fav-a5", "A5", "13800000041")
    b, b_token = await create_user(test_db, "fav-b5", "B5", "13800000042")

    group = await create_group(client, a_token, "标签测试组")
    group_id = group["id"]
    await add_member(client, a_token, group_id, b.phone)

    item_one = await create_item(client, a_token, "第一条价格说明", tags=["母线", "价格"])
    await create_item(client, a_token, "第二条内容", tags=["母线"])
    await create_item(client, a_token, "第三条内容", tags=["其他"])

    tag_search = await search(client, b_token, keyword="价格")
    assert tag_search["items"] == []
    await share_item(
        client,
        a_token,
        item_one["id"],
        [{"target_type": "group", "target_id": str(group_id)}],
    )
    tag_search = await search(client, b_token, keyword="价格")
    assert [item["id"] for item in tag_search["items"]] == [item_one["id"]]

    # B 只能看到自己的标签，看不到 A 的标签
    b_tags = await client.get("/api/favorites/tags", headers=auth(b_token))
    assert b_tags.json()["data"]["items"] == []

    a_tags = await client.get("/api/favorites/tags", headers=auth(a_token))
    tag_items = a_tags.json()["data"]["items"]
    assert {item["name"] for item in tag_items} == {"母线", "价格", "其他"}
    mother_tag = next(item for item in tag_items if item["name"] == "母线")
    assert mother_tag["item_count"] == 2

    filtered = await client.get(
        "/api/favorites",
        params={"scope": "mine", "tag_id": mother_tag["id"], "page": 1, "page_size": 20},
        headers=auth(a_token),
    )
    assert filtered.status_code == 200
    assert len(filtered.json()["data"]["items"]) == 2

    first_page = await client.get(
        "/api/favorites",
        params={"scope": "mine", "page": 1, "page_size": 2},
        headers=auth(a_token),
    )
    first_data = first_page.json()["data"]
    assert len(first_data["items"]) == 2
    assert first_data["total"] == 3
    assert first_data["has_more"] is True

    second_page = await client.get(
        "/api/favorites",
        params={"scope": "mine", "page": 2, "page_size": 2},
        headers=auth(a_token),
    )
    second_data = second_page.json()["data"]
    assert len(second_data["items"]) == 1
    assert second_data["has_more"] is False


@pytest.mark.asyncio
async def test_share_target_validation(
    client: AsyncClient,
    test_db: async_sessionmaker[AsyncSession],
):
    a, a_token = await create_user(test_db, "fav-a6", "A6", "13800000051")
    b, b_token = await create_user(test_db, "fav-b6", "B6", "13800000052")

    b_group = await create_group(client, b_token, "B的组")
    a_item = await create_item(client, a_token, "A的内容")

    # 不能共享给别人的组
    response = await client.put(
        f"/api/favorites/{a_item['id']}/shares",
        json={"targets": [{"target_type": "group", "target_id": str(b_group["id"])}]},
        headers=auth(a_token),
    )
    assert response.status_code == 403

    # 非同组成员不能按 user_id 直接共享
    response = await client.put(
        f"/api/favorites/{a_item['id']}/shares",
        json={"targets": [{"target_type": "user", "target_id": b.id}]},
        headers=auth(a_token),
    )
    assert response.status_code == 400

    # 精确手机号可以直共享
    await share_item(
        client,
        a_token,
        a_item["id"],
        [{"target_type": "phone", "target_id": b.phone}],
    )
    b_result = await search(client, b_token, keyword="A的内容")
    assert [item["id"] for item in b_result["items"]] == [a_item["id"]]

    # 编辑保存时，已存在的手机号直共享目标可以按 user_id 保留
    preserve = await client.put(
        f"/api/favorites/{a_item['id']}/shares",
        json={"targets": [{"target_type": "user", "target_id": b.id}]},
        headers=auth(a_token),
    )
    assert preserve.status_code == 200, preserve.text
    b_result = await search(client, b_token, keyword="A的内容")
    assert [item["id"] for item in b_result["items"]] == [a_item["id"]]

    # 重复添加成员幂等；同名小组拒绝
    group = await create_group(client, a_token, "重复测试组")
    group_id = group["id"]
    first = await add_member(client, a_token, group_id, b.phone)
    second = await add_member(client, a_token, group_id, b.phone)
    assert first["already_member"] is False
    assert second["already_member"] is True

    duplicate = await client.post(
        "/api/favorite-groups", json={"name": "重复测试组"}, headers=auth(a_token)
    )
    assert duplicate.status_code == 200
    duplicate_data = duplicate.json()["data"]
    assert duplicate_data["already_exists"] is True
    assert duplicate_data["id"] == group_id


@pytest.mark.asyncio
async def test_create_multiple_groups_with_different_names(
    client: AsyncClient,
    test_db: async_sessionmaker[AsyncSession],
):
    _, token = await create_user(test_db, "fav-create-multi", "多组用户", "13800000075")

    first = await create_group(client, token, "第一小组")
    second = await create_group(client, token, "第二小组")

    assert first["id"] != second["id"]
    assert first["name"] == "第一小组"
    assert second["name"] == "第二小组"


@pytest.mark.asyncio
async def test_content_security_blocks_risky_text(
    client: AsyncClient,
    test_db: async_sessionmaker[AsyncSession],
    monkeypatch,
):
    async def _risky(_openid: str, _content: str) -> dict:
        return {"suggest": "risky", "label": 20001}

    monkeypatch.setattr(favorites_api, "check_text_security", _risky)

    _, token = await create_user(test_db, "fav-risk", "风险用户", "13800000061")
    response = await client.post(
        "/api/favorites",
        json={"content": "包含风险的内容", "tags": []},
        headers=auth(token),
    )
    assert response.status_code == 400
    assert "敏感" in response.json()["detail"]


@pytest.mark.asyncio
async def test_search_members_by_name_and_add(
    client: AsyncClient,
    test_db: async_sessionmaker[AsyncSession],
):
    a, a_token = await create_user(test_db, "fav-a7", "组长A", "13800000071")
    b, b_token = await create_user(test_db, "fav-b7", "张三", "13800000072")
    c, c_token = await create_user(test_db, "fav-c7", "李四", "13800000073")
    d, _ = await create_user(test_db, "fav-d7", "张三丰", "13800000074")

    group = await create_group(client, a_token, "姓名搜索组")
    group_id = group["id"]

    empty = await client.get(
        f"/api/favorite-groups/{group_id}/member-candidates",
        params={"keyword": ""},
        headers=auth(a_token),
    )
    assert empty.status_code == 200
    assert empty.json()["data"]["items"] == []

    search = await client.get(
        f"/api/favorite-groups/{group_id}/member-candidates",
        params={"keyword": "张"},
        headers=auth(a_token),
    )
    assert search.status_code == 200, search.text
    items = search.json()["data"]["items"]
    ids = {item["user_id"] for item in items}
    assert ids == {b.id, d.id}
    assert c.id not in ids
    assert a.id not in ids
    for item in items:
        assert "openid" not in item
        assert "****" in item["phone"]

    # 非组长不能搜索成员
    await add_member(client, a_token, group_id, c.phone)
    denied = await client.get(
        f"/api/favorite-groups/{group_id}/member-candidates",
        params={"keyword": "张"},
        headers=auth(c_token),
    )
    assert denied.status_code == 403

    # 按姓名搜索结果中的 user_id 添加成员
    added = await client.post(
        f"/api/favorite-groups/{group_id}/members",
        json={"user_id": b.id},
        headers=auth(a_token),
    )
    assert added.status_code == 200, added.text
    assert added.json()["data"]["already_member"] is False

    # 已加入的成员不再出现在候选结果中
    search_after = await client.get(
        f"/api/favorite-groups/{group_id}/member-candidates",
        params={"keyword": "张"},
        headers=auth(a_token),
    )
    ids_after = {item["user_id"] for item in search_after.json()["data"]["items"]}
    assert ids_after == {d.id}
