"""收藏与共享模块的请求模型。"""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class FavoriteCreate(BaseModel):
    content: str = Field(..., max_length=5000, description="收藏文字")
    tags: List[str] = Field(default_factory=list, description="标签名称列表")


class FavoriteUpdate(BaseModel):
    content: Optional[str] = Field(None, max_length=5000)
    tags: Optional[List[str]] = None


class ShareTargetIn(BaseModel):
    target_type: Literal["group", "user", "phone"] = Field(..., description="共享目标类型")
    target_id: str = Field(..., description="组 ID、用户 ID 或精确手机号")


class ShareUpdate(BaseModel):
    targets: List[ShareTargetIn] = Field(default_factory=list)


class GroupCreate(BaseModel):
    name: str = Field(..., max_length=30)


class GroupUpdate(BaseModel):
    name: str = Field(..., max_length=30)


class MemberAdd(BaseModel):
    phone: Optional[str] = Field(None, max_length=20, description="成员精确手机号")
    user_id: Optional[str] = Field(None, max_length=36, description="按姓名搜索后选择的用户ID")


class OwnerTransfer(BaseModel):
    user_id: str = Field(..., max_length=36, description="新组长用户 ID，必须是当前组成员")
