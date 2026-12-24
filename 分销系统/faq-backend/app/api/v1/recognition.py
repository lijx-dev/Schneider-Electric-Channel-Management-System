"""认可计划系统 API 路由."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import select, delete, and_
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    get_current_user_id,
    require_manager_role,
    require_sales_role,
    require_specialist_or_manager,
    require_specialist_role,
)
from app.db.session import get_db
from app.models.recognition import (
    RecognitionAnnualSnapshot,
    RecognitionAward,
    RecognitionPoints,
    RecognitionRulesConfig,
    RecognitionScoringCriteria,
    RecognitionSubmission,
    RecognitionSurvey,
)
from app.models.user import User
from app.schemas.recognition import (
    AnnualSnapshotResponse,
    AwardResultResponse,
    CalculateRequest,
    FormConfigResponse,
    NominationStatsResponse,
    PointsAdjustRequest,
    PointsStatusResponse,
    PointsTransactionResponse,
    PublishRequest,
    RankingEntry,
    RankingPageResponse,
    RecognitionUserResponse,
    RoleUpdateRequest,
    RuleConfigResponse,
    RuleConfigUpdate,
    ScoringCriteriaCreate,
    ScoringCriteriaFullResponse,
    ScoringCriteriaUpdate,
    SubmissionCreate,
    SubmissionResponse,
    SubmissionReview,
    SubmissionUpdate,
    SurveyCreate,
    SurveyDetailResponse,
    SurveyProgressResponse,
    SurveyResultResponse,
    SurveyStatusResponse,
)
from app.services.recognition import (
    QUARTERLY_AWARD_TYPES,
    SUBMISSION_TYPE_MAP,
    AWARD_TYPE_MAP,
    calculate_monthly_star,
    calculate_sales_mvp,
    calculate_quarterly_award,
    calculate_annual_star,
    score_quarterly_content,
    award_points,
    get_form_config,
    get_level_info,
    get_rule_value,
    resolve_nominee_user_ids,
    _get_user_names,
)

router = APIRouter(prefix="/recognition", tags=["认可计划"])

# ── 角色校验别名（从 deps.py 导入） ────────────────────────────────────────

VALID_ROLES = {"distributor", "sales", "specialist", "manager"}

require_manager = require_manager_role
require_sales = require_sales_role
require_specialist = require_specialist_role


# ── 辅助函数 ─────────────────────────────────────────────────────────────

async def _get_user_name(db: AsyncSession, user_id: str) -> str:
    result = await db.execute(select(User.real_name).where(User.id == user_id))
    name = result.scalar_one_or_none()
    return name or user_id


async def _get_recognition_role(db: AsyncSession, user_id: str) -> Optional[str]:
    result = await db.execute(select(User.recognition_role).where(User.id == user_id))
    return result.scalar_one_or_none()


async def _validate_quarterly_target(
    db: AsyncSession, operator_id: str, content
) -> tuple[bool, str]:
    """校验季度申报的「申报对象」（经理代他人申报时生效）.

    content_json.target_user_id 存在即代表代报：只允许经理操作，
    且被申报人必须是专员（季度奖与年度之星均只在专员范围内评选）。
    返回 (是否通过, 错误提示)。
    """
    if not isinstance(content, dict):
        return True, ""

    target_id = str(content.get("target_user_id") or "").strip()
    if not target_id:
        return True, ""

    # 申报对象就是本人：等价于普通自报，不做代报限制
    if target_id == operator_id:
        return True, ""

    operator_role = await _get_recognition_role(db, operator_id)
    if operator_role != "manager":
        return False, "仅经理可代他人申报"

    target_role = await _get_recognition_role(db, target_id)
    if target_role is None:
        return False, "未找到申报对象，请从列表中选择"
    if target_role != "specialist":
        return False, "季度奖项仅可代专员申报"
    return True, ""


async def _build_submission_response(db: AsyncSession, sub: RecognitionSubmission) -> dict:
    try:
        content = json.loads(sub.content_json) if isinstance(sub.content_json, str) else sub.content_json
    except (json.JSONDecodeError, AttributeError):
        content = sub.content_json

    # 微光提名的被提名人存的是 user_id，后台展示时解析成姓名
    nominee_name = None
    # 季度奖项的申报对象（经理代报时为被申报人，否则视为本人）
    target_user_id = None
    target_name = None
    if isinstance(content, dict):
        if sub.submission_type == "nomination":
            nominee_id = str(content.get("nominee_id") or "").strip()
            if nominee_id:
                resolved, _unresolved = await resolve_nominee_user_ids(db, [nominee_id])
                resolved_id = resolved.get(nominee_id)
                if resolved_id:
                    nominee_name = await _get_user_name(db, resolved_id)
        else:
            raw_target = str(content.get("target_user_id") or "").strip()
            if raw_target:
                target_user_id = raw_target
                target_name = await _get_user_name(db, raw_target)

    return {
        "id": sub.id,
        "applicant_id": sub.applicant_id,
        "applicant_name": await _get_user_name(db, sub.applicant_id),
        "submission_type": sub.submission_type,
        "content_json": content,
        "nominee_name": nominee_name,
        "target_user_id": target_user_id,
        "target_name": target_name,
        "is_proxy": bool(target_user_id and target_user_id != sub.applicant_id),
        "attachments": sub.attachments,
        "status": sub.status,
        "reviewed_by": sub.reviewed_by,
        "reviewer_name": await _get_user_name(db, sub.reviewed_by) if sub.reviewed_by else None,
        "reviewed_at": sub.reviewed_at,
        "review_comment": sub.review_comment,
        "review_score": sub.review_score,
        "quarter": sub.quarter,
        "year": sub.year,
        "submission_month": sub.submission_month,
        "created_at": sub.created_at,
        "updated_at": sub.updated_at,
    }


# ═══════════════════════════════════════════════════════════════════════════
# 成就申报
# ═══════════════════════════════════════════════════════════════════════════

@router.get("/submissions/form-config")
async def get_submission_form_config(
    type: str = Query(..., description="申报类型"),
    user_id: str = Depends(require_specialist_or_manager),
    db: AsyncSession = Depends(get_db),
):
    """获取某类型申报表单的预定义选项（从scoring_criteria动态加载）."""
    if type == "nomination":
        # 微光提名不适用预定义选项，返回特殊结构
        return {
            "code": 0,
            "data": {
                "submission_type": "nomination",
                "award_name": "微光之星",
                "description": "提名同事的微小正向贡献，随时提名，不限次数",
                "items": [],  # 微光提名用自由文本模式
                "is_nomination": True,
            },
        }

    if type not in SUBMISSION_TYPE_MAP:
        return {"code": 1, "message": f"不支持的申报类型: {type}"}

    config = await get_form_config(db, type)
    return {"code": 0, "data": config}


@router.post("/submissions")
async def create_submission(
    body: SubmissionCreate,
    user_id: str = Depends(require_specialist_or_manager),
    db: AsyncSession = Depends(get_db),
):
    """提交申报（含5种类型）."""
    if body.submission_type not in SUBMISSION_TYPE_MAP:
        return {"code": 1, "message": f"不支持的申报类型: {body.submission_type}"}

    # 微光提名校验：被提名人必须有效且不可自提
    if body.submission_type == "nomination":
        nominee_id = body.content_json.get("nominee_id", "")
        nominee_id = str(nominee_id).strip() if nominee_id is not None else ""
        if not nominee_id:
            return {"code": 1, "message": "请选择被提名人"}
        resolved, _unresolved = await resolve_nominee_user_ids(db, [nominee_id])
        target_id = resolved.get(nominee_id)
        if not target_id:
            return {"code": 1, "message": "未找到被提名人，请从列表中选择"}
        if target_id == user_id:
            return {"code": 1, "message": "不可提名自己"}

    # 季度奖项：经理可代专员申报，申报对象存在 content_json.target_user_id
    if body.submission_type in QUARTERLY_AWARD_TYPES:
        ok, message = await _validate_quarterly_target(db, user_id, body.content_json)
        if not ok:
            return {"code": 1, "message": message}

    sub = RecognitionSubmission(
        applicant_id=user_id,
        submission_type=body.submission_type,
        content_json=json.dumps(body.content_json, ensure_ascii=False),
        attachments=body.attachments,
        status="submitted",
        quarter=body.quarter,
        year=body.year,
        submission_month=body.submission_month,
    )
    db.add(sub)
    await db.flush()
    await db.refresh(sub)

    data = await _build_submission_response(db, sub)
    return {"code": 0, "data": data}


@router.put("/submissions/{submission_id}")
async def update_submission(
    submission_id: int,
    body: SubmissionUpdate,
    user_id: str = Depends(require_specialist_or_manager),
    db: AsyncSession = Depends(get_db),
):
    """修改申报（仅草稿状态可修改）."""
    result = await db.execute(
        select(RecognitionSubmission).where(
            RecognitionSubmission.id == submission_id,
            RecognitionSubmission.applicant_id == user_id,
        )
    )
    sub = result.scalar_one_or_none()
    if not sub:
        return {"code": 1, "message": "申报不存在或无权修改"}

    if sub.status not in ("draft",):
        return {"code": 1, "message": "仅草稿状态可修改"}

    if body.content_json is not None:
        # 季度奖项同样校验申报对象，避免改稿时绕过代报限制
        if sub.submission_type in QUARTERLY_AWARD_TYPES:
            ok, message = await _validate_quarterly_target(db, user_id, body.content_json)
            if not ok:
                return {"code": 1, "message": message}
        sub.content_json = json.dumps(body.content_json, ensure_ascii=False)
    if body.attachments is not None:
        sub.attachments = body.attachments
    if body.quarter is not None:
        sub.quarter = body.quarter
    if body.year is not None:
        sub.year = body.year
    if body.submission_month is not None:
        sub.submission_month = body.submission_month

    await db.flush()
    await db.refresh(sub)
    data = await _build_submission_response(db, sub)
    return {"code": 0, "data": data}


@router.get("/submissions")
async def get_my_submissions(
    type: Optional[str] = Query(None, description="按类型筛选"),
    user_id: str = Depends(require_specialist_or_manager),
    db: AsyncSession = Depends(get_db),
):
    """获取我的申报列表."""
    conditions = [RecognitionSubmission.applicant_id == user_id]
    if type:
        conditions.append(RecognitionSubmission.submission_type == type)

    result = await db.execute(
        select(RecognitionSubmission)
        .where(*conditions)
        .order_by(RecognitionSubmission.created_at.desc())
    )
    subs = result.scalars().all()

    data = [await _build_submission_response(db, s) for s in subs]
    return {"code": 0, "data": data}


@router.get("/submissions/stats")
async def get_nomination_stats(
    month: str = Query(..., description="月份 yyyy-mm"),
    user_id: str = Depends(require_specialist_or_manager),
    db: AsyncSession = Depends(get_db),
):
    """当月提名统计."""
    result = await db.execute(
        select(RecognitionSubmission).where(
            RecognitionSubmission.submission_type == "nomination",
            RecognitionSubmission.submission_month == month,
            RecognitionSubmission.status == "approved",
        )
    )
    subs = result.scalars().all()

    counts: dict[str, dict] = {}
    for s in subs:
        try:
            content = json.loads(s.content_json) if isinstance(s.content_json, str) else s.content_json
            nominee_id = content.get("nominee_id", "")
            nominee_id = str(nominee_id).strip() if nominee_id is not None else ""
            if nominee_id:
                if nominee_id not in counts:
                    counts[nominee_id] = {"nominee_id": nominee_id, "nominee_name": "", "count": 0}
                counts[nominee_id]["count"] += 1
        except (json.JSONDecodeError, AttributeError):
            pass

    # 被提名人可能存的是用户ID或姓名，统一解析为真实 user_id
    if counts:
        resolved, _unresolved = await resolve_nominee_user_ids(db, list(counts.keys()))
        merged: dict[str, dict] = {}
        for raw_value, info in counts.items():
            user_id = resolved.get(raw_value, raw_value)
            if user_id not in merged:
                merged[user_id] = {"nominee_id": user_id, "nominee_name": "", "count": 0}
            merged[user_id]["count"] += info["count"]
        counts = merged

        names = await _get_user_names(db, list(counts.keys()))
        for uid, info in counts.items():
            info["nominee_name"] = names.get(uid, uid)

    return {
        "code": 0,
        "data": {
            "month": month,
            "nominations": sorted(counts.values(), key=lambda x: x["count"], reverse=True),
        },
    }


@router.get("/submissions/all")
async def get_all_submissions(
    status: Optional[str] = Query(None, description="按状态筛选"),
    type: Optional[str] = Query(None, description="按类型筛选"),
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """获取全部申报（审核用）."""
    conditions = []
    if status:
        conditions.append(RecognitionSubmission.status == status)
    if type:
        conditions.append(RecognitionSubmission.submission_type == type)

    result = await db.execute(
        select(RecognitionSubmission)
        .where(*conditions)
        .order_by(RecognitionSubmission.created_at.desc())
    )
    subs = result.scalars().all()

    data = [await _build_submission_response(db, s) for s in subs]
    return {"code": 0, "data": data}


@router.post("/submissions/{submission_id}/review")
async def review_submission(
    submission_id: int,
    body: SubmissionReview,
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """审核申报."""
    result = await db.execute(
        select(RecognitionSubmission).where(RecognitionSubmission.id == submission_id)
    )
    sub = result.scalar_one_or_none()
    if not sub:
        return {"code": 1, "message": "申报不存在"}

    if body.action == "approve":
        sub.status = "approved"
    elif body.action == "reject":
        sub.status = "rejected"
    else:
        return {"code": 1, "message": "无效的审核操作"}

    sub.reviewed_by = user_id
    sub.reviewed_at = datetime.now(timezone.utc)
    sub.review_comment = body.review_comment
    sub.review_score = body.review_score

    await db.flush()
    await db.refresh(sub)
    data = await _build_submission_response(db, sub)
    return {"code": 0, "data": data}


# ═══════════════════════════════════════════════════════════════════════════
# 销售评分
# ═══════════════════════════════════════════════════════════════════════════

# 业务时区：月末评分提醒按 Asia/Shanghai 判断，后端默认月份也用它，
# 避免容器跑在 UTC 时，每月 1 日 0:00~8:00 之间把「上月」算错。
BUSINESS_TIMEZONE = timezone(timedelta(hours=8), name="Asia/Shanghai")


def _previous_month(now: Optional[datetime] = None) -> str:
    """评分针对上月表现：返回上月 yyyy-mm（默认按 Asia/Shanghai 当前时间取上月）."""
    now = now or datetime.now(BUSINESS_TIMEZONE)
    if now.month == 1:
        return f"{now.year - 1}-12"
    return f"{now.year}-{now.month - 1:02d}"

@router.get("/surveys/status")
async def get_survey_status(
    month: Optional[str] = Query(None, description="月份 yyyy-mm，默认上月"),
    user_id: str = Depends(require_sales),
    db: AsyncSession = Depends(get_db),
):
    """获取评分状态 + 全部专员列表（销售自行选择打分，默认评上月表现）."""
    if not month:
        month = _previous_month()

    # 全部专员（不再依赖销售-专员映射）
    specialist_result = await db.execute(
        select(User)
        .where(User.recognition_role == "specialist")
        .order_by(User.real_name)
    )
    specialists_users = specialist_result.scalars().all()

    # 检查本月已提交的评分
    survey_result = await db.execute(
        select(RecognitionSurvey).where(
            RecognitionSurvey.rater_id == user_id,
            RecognitionSurvey.survey_month == month,
        )
    )
    submitted_surveys = survey_result.scalars().all()
    submitted = len(submitted_surveys) > 0

    submitted_map = {s.target_id: s for s in submitted_surveys}

    specialists = []
    for u in specialists_users:
        sp_info = {
            "specialist_id": u.id,
            "specialist_name": u.real_name or u.id,
        }
        if u.id in submitted_map:
            sp_info["scores"] = {
                "efficiency": submitted_map[u.id].score_efficiency,
                "response": submitted_map[u.id].score_response,
                "training": submitted_map[u.id].score_training,
                "communication": submitted_map[u.id].score_communication,
            }
        specialists.append(sp_info)

    # 真实进度：只统计「当前仍是专员」的评分对象，
    # 避免某人被取消专员角色后 rated_count 超过 total_count。
    specialist_ids = {u.id for u in specialists_users}
    rated_ids = {tid for tid in submitted_map if tid in specialist_ids}

    return {
        "code": 0,
        "data": {
            "survey_month": month,
            # submitted 保持旧语义（本月是否提交过任意一条），前端「已评分只读」依赖它
            "submitted": submitted,
            "rated_count": len(rated_ids),
            "total_count": len(specialist_ids),
            "specialists": specialists,
        },
    }


@router.post("/surveys")
async def submit_survey(
    body: SurveyCreate,
    user_id: str = Depends(require_sales),
    db: AsyncSession = Depends(get_db),
):
    """提交满意度评分."""
    # ① 目标必须是专员角色（销售自行选择，不再校验映射关系）
    target_result = await db.execute(select(User).where(User.id == body.target_id))
    target = target_result.scalar_one_or_none()
    if not target or target.recognition_role != "specialist":
        return {"code": 1, "message": "评分对象无效：用户不存在或不是专员"}

    # ② 唯一约束校验（每销售对每专员每月一次）
    existing = await db.execute(
        select(RecognitionSurvey).where(
            RecognitionSurvey.rater_id == user_id,
            RecognitionSurvey.target_id == body.target_id,
            RecognitionSurvey.survey_month == body.survey_month,
        )
    )
    if existing.scalar_one_or_none():
        return {"code": 1, "message": "本月已提交评分，不可修改"}

    # ③ 0 分视为 N/A，归一化为 None（不计入统计平均分）
    def _normalize(v: Optional[int]) -> Optional[int]:
        return None if v in (None, 0) else v

    survey = RecognitionSurvey(
        rater_id=user_id,
        target_id=body.target_id,
        survey_month=body.survey_month,
        score_efficiency=_normalize(body.score_efficiency),
        score_response=_normalize(body.score_response),
        score_training=_normalize(body.score_training),
        score_communication=_normalize(body.score_communication),
        submitted_at=datetime.now(timezone.utc),
    )
    db.add(survey)
    await db.flush()
    return {"code": 0, "data": {"message": "评分提交成功"}}


@router.get("/surveys/results")
async def get_survey_results(
    month: Optional[str] = Query(None, description="月份"),
    user_id: str = Depends(require_specialist),
    db: AsyncSession = Depends(get_db),
):
    """获取评分汇总（专员端匿名）."""
    if not month:
        now = datetime.now()
        month = f"{now.year}-{now.month:02d}"

    result = await db.execute(
        select(RecognitionSurvey).where(RecognitionSurvey.survey_month == month)
    )
    surveys = result.scalars().all()

    # 按 target_id 分组
    grouped: dict[str, list] = {}
    for s in surveys:
        grouped.setdefault(s.target_id, []).append(s)

    names = await _get_user_names(db, list(grouped.keys()))

    results = []
    for target_id, items in grouped.items():
        dims = {
            "efficiency": [s.score_efficiency for s in items if s.score_efficiency is not None],
            "response": [s.score_response for s in items if s.score_response is not None],
            "training": [s.score_training for s in items if s.score_training is not None],
            "communication": [s.score_communication for s in items if s.score_communication is not None],
        }
        avg = {}
        for key, vals in dims.items():
            avg[key] = round(sum(vals) / len(vals), 2) if vals else None

        # 计算中位数总分
        totals = []
        for s in items:
            valid = [getattr(s, d) for d in ["score_efficiency", "score_response", "score_training", "score_communication"] if getattr(s, d) is not None]
            if valid:
                totals.append(sum(valid))
        import statistics
        median = statistics.median(totals) if totals else None

        results.append({
            "survey_month": month,
            "target_id": target_id,
            "target_name": names.get(target_id, target_id),
            "avg_scores": avg,
            "median_score": round(median, 2) if median else None,
            "rater_count": len(items),
        })

    return {"code": 0, "data": results}


@router.get("/surveys/details")
async def get_survey_details(
    month: Optional[str] = Query(None, description="月份"),
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """获取评分明细（经理端含提交人）."""
    if not month:
        now = datetime.now()
        month = f"{now.year}-{now.month:02d}"

    result = await db.execute(
        select(RecognitionSurvey).where(RecognitionSurvey.survey_month == month)
    )
    surveys = result.scalars().all()

    rater_ids = list(set(s.rater_id for s in surveys))
    target_ids = list(set(s.target_id for s in surveys))
    all_ids = rater_ids + target_ids
    names = await _get_user_names(db, all_ids)

    results = []
    for s in surveys:
        results.append({
            "survey_month": s.survey_month,
            "rater_id": s.rater_id,
            "rater_name": names.get(s.rater_id, s.rater_id),
            "target_id": s.target_id,
            "target_name": names.get(s.target_id, s.target_id),
            "scores": {
                "efficiency": s.score_efficiency,
                "response": s.score_response,
                "training": s.score_training,
                "communication": s.score_communication,
            },
            "submitted_at": s.submitted_at,
        })

    return {"code": 0, "data": results}


@router.get("/surveys/export")
async def export_surveys(
    month: Optional[str] = Query(None, description="评分月份，如 2026-08"),
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """导出评分明细 Excel（经理端含提交人，用于追溯销售反馈）."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    if not month:
        now = datetime.now()
        month = f"{now.year}-{now.month:02d}"

    result = await db.execute(
        select(RecognitionSurvey).where(RecognitionSurvey.survey_month == month)
    )
    surveys = result.scalars().all()

    rater_ids = list(set(s.rater_id for s in surveys))
    target_ids = list(set(s.target_id for s in surveys))
    names = await _get_user_names(db, rater_ids + target_ids)

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "评分明细"

    headers = ["评分月份", "销售（提交人）", "评分专员", "报备处理效率", "沟通顺畅程度", "分销商诉求响应", "分销商赋能培训支持", "提交时间"]
    rows = []
    for s in surveys:
        rows.append([
            s.survey_month,
            names.get(s.rater_id, s.rater_id),
            names.get(s.target_id, s.target_id),
            _xlsx_blank(s.score_efficiency),
            _xlsx_blank(s.score_communication),
            _xlsx_blank(s.score_response),
            _xlsx_blank(s.score_training),
            s.submitted_at.strftime("%Y-%m-%d %H:%M:%S") if s.submitted_at else "",
        ])

    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for row in rows:
        sheet.append(row)
    sheet.auto_filter.ref = sheet.dimensions
    sheet.freeze_panes = "A2"
    for column_cells in sheet.columns:
        max_length = max(len(str(cell.value or "")) for cell in column_cells)
        sheet.column_dimensions[column_cells[0].column_letter].width = min(max(max_length + 2, 10), 36)

    stream = BytesIO()
    workbook.save(stream)
    stream.seek(0)

    filename = f"评分明细-{month}.xlsx"
    return StreamingResponse(
        stream,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


def _xlsx_blank(v: Optional[int]):
    """导出时 0/N/A 显示为 'N/A'，与其他维度保持一致."""
    return v if v is not None else "N/A"


@router.get("/surveys/progress")
async def get_survey_progress(
    month: Optional[str] = Query(None, description="月份"),
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """获取评分进度."""
    if not month:
        month = _previous_month()

    # 所有销售
    sales_result = await db.execute(
        select(User).where(User.recognition_role == "sales")
    )
    all_sales = sales_result.scalars().all()

    # 已提交的销售
    submitted_result = await db.execute(
        select(RecognitionSurvey.rater_id).where(
            RecognitionSurvey.survey_month == month
        ).distinct()
    )
    submitted_ids = set(row[0] for row in submitted_result)

    unsubmitted = []
    for s in all_sales:
        if s.id not in submitted_ids:
            unsubmitted.append({
                "sales_id": s.id,
                "sales_name": s.real_name or s.id,
            })

    return {
        "code": 0,
        "data": {
            "survey_month": month,
            "total_sales": len(all_sales),
            "submitted_count": len(submitted_ids),
            "unsubmitted_sales": unsubmitted,
        },
    }


# ═══════════════════════════════════════════════════════════════════════════
# 积分相关
# ═══════════════════════════════════════════════════════════════════════════

@router.get("/points")
async def get_my_points(
    user_id: str = Depends(require_specialist_or_manager),
    db: AsyncSession = Depends(get_db),
):
    """获取我的积分和等级."""
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        return {"code": 1, "message": "用户不存在"}

    score = user.recognition_score or 0
    level_info = get_level_info(score)

    next_level = None
    points_to_next = None
    for name, icon, low, high in [
        ("启明星", "☆", 0, 100),
        ("灿星", "★", 101, 300),
        ("耀星", "✦", 301, 600),
        ("极星", "✧", 601, None),
    ]:
        if score <= (high or float("inf")):
            idx = ["启明星", "灿星", "耀星", "极星"].index(name)
            if idx < 3:
                next_level = ["灿星", "耀星", "极星"][idx]
                points_to_next = ["101", "301", "601"][idx]
                points_to_next = int(points_to_next) - score
            break

    return {
        "code": 0,
        "data": {
            "user_id": user_id,
            "total_score": score,
            "level": level_info["level"],
            "level_icon": level_info["level_icon"],
            "next_level": next_level,
            "points_to_next": points_to_next,
        },
    }


@router.get("/points/ranking")
async def get_points_ranking(
    user_id: str = Depends(require_specialist_or_manager),
    db: AsyncSession = Depends(get_db),
):
    """获取积分排行（所有专员）."""
    result = await db.execute(
        select(User)
        .where(User.recognition_role == "specialist")
        .order_by(User.recognition_score.desc())
    )
    specialists = result.scalars().all()

    ranking = []
    for rank, sp in enumerate(specialists, 1):
        score = sp.recognition_score or 0
        level_info = get_level_info(score)
        ranking.append({
            "rank": rank,
            "user_id": sp.id,
            "user_name": sp.real_name or sp.id,
            "total_score": score,
            "level": level_info["level"],
            "level_icon": level_info["level_icon"],
        })

    return {"code": 0, "data": ranking}


@router.get("/points/transactions")
async def get_points_transactions(
    user_id: str = Depends(require_specialist_or_manager),
    db: AsyncSession = Depends(get_db),
):
    """获取积分明细."""
    result = await db.execute(
        select(RecognitionPoints)
        .where(RecognitionPoints.user_id == user_id)
        .order_by(RecognitionPoints.created_at.desc())
    )
    transactions = result.scalars().all()

    return {
        "code": 0,
        "data": [
            {
                "id": t.id,
                "point_change": t.point_change,
                "reason": t.reason,
                "award_type": t.award_type,
                "related_month": t.related_month,
                "related_quarter": t.related_quarter,
                "created_at": t.created_at,
            }
            for t in transactions
        ],
    }


@router.post("/points/adjust")
async def adjust_points(
    body: PointsAdjustRequest,
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """手动调整积分."""
    result = await db.execute(select(User).where(User.id == body.user_id))
    user = result.scalar_one_or_none()
    if not user:
        return {"code": 1, "message": "用户不存在"}

    user.recognition_score = (user.recognition_score or 0) + body.point_change

    record = RecognitionPoints(
        user_id=body.user_id,
        point_change=body.point_change,
        reason=body.reason,
        award_type="manual_adjust",
        created_at=datetime.now(timezone.utc),
    )
    db.add(record)
    await db.flush()

    return {"code": 0, "data": {"message": "积分调整成功", "new_score": user.recognition_score}}


# ═══════════════════════════════════════════════════════════════════════════
# 评选发布
# ═══════════════════════════════════════════════════════════════════════════

@router.post("/awards/calculate-monthly")
async def calculate_monthly(
    body: CalculateRequest,
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """触发月度评选计算（微光之星 + 销圈人气王）."""
    if not body.month:
        return {"code": 1, "message": "请指定月份"}

    month = body.month
    year = int(month.split("-")[0])

    # 幂等覆盖：先清掉该月未发布的旧结果，避免重复点击累积出多份记录。
    # 已发布的记录不动（积分已发放），此时直接拒绝重算，需先撤销发布。
    published_result = await db.execute(
        select(RecognitionAward.id).where(
            RecognitionAward.award_month == month,
            RecognitionAward.award_type.in_(("monthly_star", "monthly_mvp")),
            RecognitionAward.published == True,
        )
    )
    if published_result.first():
        return {"code": 1, "message": f"{month} 的评选结果已发布，请先撤销发布后再重新计算"}

    await db.execute(
        delete(RecognitionAward).where(
            RecognitionAward.award_month == month,
            RecognitionAward.award_type.in_(("monthly_star", "monthly_mvp")),
            RecognitionAward.published == False,
        )
    )

    results = []

    # 微光之星
    stars = await calculate_monthly_star(db, month)
    for s in stars:
        award = RecognitionAward(
            user_id=s["user_id"],
            award_type="monthly_star",
            award_name="微光之星",
            rank=s["rank"],
            points_awarded=s["points"],
            award_month=month,
            award_year=year,
            published=False,
            created_at=datetime.now(timezone.utc),
        )
        db.add(award)
        results.append({"type": "monthly_star", "user_name": s["user_name"], "rank": s["rank"]})

    # 销圈人气王
    mvps = await calculate_sales_mvp(db, month)
    for mvp in mvps:
        award = RecognitionAward(
            user_id=mvp["user_id"],
            award_type="monthly_mvp",
            award_name="销圈人气王",
            rank=mvp["rank"],
            score=mvp["score"],
            points_awarded=mvp["points"],
            award_month=month,
            award_year=year,
            published=False,
            created_at=datetime.now(timezone.utc),
        )
        db.add(award)
        results.append({"type": "monthly_mvp", "user_name": mvp["user_name"], "rank": mvp["rank"]})

    await db.flush()
    return {"code": 0, "data": {"month": month, "results": results}}


@router.post("/awards/calculate-quarterly")
async def calculate_quarterly(
    body: CalculateRequest,
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """触发季度评选计算."""
    if not body.quarter or not body.year:
        return {"code": 1, "message": "请指定季度和年份"}

    # 幂等覆盖：同季度同奖项只保留本次计算结果
    quarter_label = f"{body.year}-Q{body.quarter}"
    published_result = await db.execute(
        select(RecognitionAward.id).where(
            RecognitionAward.award_quarter == quarter_label,
            RecognitionAward.award_type.in_(QUARTERLY_AWARD_TYPES),
            RecognitionAward.published == True,
        )
    )
    if published_result.first():
        return {"code": 1, "message": f"{quarter_label} 的评选结果已发布，请先撤销发布后再重新计算"}

    await db.execute(
        delete(RecognitionAward).where(
            RecognitionAward.award_quarter == quarter_label,
            RecognitionAward.award_type.in_(QUARTERLY_AWARD_TYPES),
            RecognitionAward.published == False,
        )
    )

    results = []
    for award_type in QUARTERLY_AWARD_TYPES:
        winners = await calculate_quarterly_award(db, award_type, body.quarter, body.year)
        for w in winners:
            award = RecognitionAward(
                user_id=w["user_id"],
                award_type=award_type,
                award_name=AWARD_TYPE_MAP.get(award_type, award_type),
                rank=w["rank"],
                score=w["score"],
                points_awarded=w["points"],
                award_quarter=quarter_label,
                award_year=body.year,
                published=False,
                created_at=datetime.now(timezone.utc),
            )
            db.add(award)
            results.append({
                "type": award_type,
                "user_name": w["user_name"],
                "rank": w["rank"],
                "score": w["score"],
            })

    await db.flush()
    return {"code": 0, "data": {"quarter": f"{body.year}-Q{body.quarter}", "results": results}}


@router.post("/awards/calculate-annual")
async def calculate_annual(
    body: CalculateRequest,
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """触发年度评选计算."""
    if not body.year:
        return {"code": 1, "message": "请指定年份"}

    # 幂等覆盖：同年度只保留本次计算结果
    published_result = await db.execute(
        select(RecognitionAward.id).where(
            RecognitionAward.award_year == body.year,
            RecognitionAward.award_type == "annual_star",
            RecognitionAward.published == True,
        )
    )
    if published_result.first():
        return {"code": 1, "message": f"{body.year} 的评选结果已发布，请先撤销发布后再重新计算"}

    await db.execute(
        delete(RecognitionAward).where(
            RecognitionAward.award_year == body.year,
            RecognitionAward.award_type == "annual_star",
            RecognitionAward.published == False,
        )
    )

    winners = await calculate_annual_star(db, body.year)
    results = []
    for w in winners:
        award = RecognitionAward(
            user_id=w["user_id"],
            award_type="annual_star",
            award_name="年度渠道之星",
            rank=w["rank"],
            score=w["weighted_score"],
            points_awarded=w["points"],
            award_year=body.year,
            published=False,
            created_at=datetime.now(timezone.utc),
        )
        db.add(award)
        results.append({
            "type": "annual_star",
            "user_name": w["user_name"],
            "rank": w["rank"],
            "weighted_score": w["weighted_score"],
        })

    await db.flush()
    return {"code": 0, "data": {"year": body.year, "results": results}}


@router.post("/awards/publish")
async def publish_awards(
    body: PublishRequest,
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """发布评选结果并发放积分."""
    if not body.award_ids:
        return {"code": 1, "message": "请指定要发布的获奖记录"}

    result = await db.execute(
        select(RecognitionAward).where(
            RecognitionAward.id.in_(body.award_ids),
            RecognitionAward.published == False,
        )
    )
    awards = result.scalars().all()

    if not awards:
        return {"code": 1, "message": "没有可发布的获奖记录"}

    published_count = 0
    for award in awards:
        award.published = True
        # 发放积分
        await award_points(
            db,
            award.user_id,
            award.award_type,
            award.rank or 1,
            related_month=award.award_month,
            related_quarter=award.award_quarter,
            award_year=award.award_year,
        )
        published_count += 1

    await db.flush()
    return {"code": 0, "data": {"message": f"已发布 {published_count} 条获奖记录并发放积分"}}


@router.post("/awards/unpublish")
async def unpublish_awards(
    body: PublishRequest,
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """撤销发布：已发布的获奖记录改回未发布，并扣回当时发放的积分.

    award_points() 无幂等去重，每次发布会新增一条积分流水并累加
    users.recognition_score，因此撤销时必须同步删除对应流水并扣回分值，
    否则重新发布会造成重复计分。
    """
    if not body.award_ids:
        return {"code": 1, "message": "请指定要撤销的获奖记录"}

    result = await db.execute(
        select(RecognitionAward).where(
            RecognitionAward.id.in_(body.award_ids),
            RecognitionAward.published == True,
        )
    )
    awards = result.scalars().all()

    if not awards:
        return {"code": 1, "message": "没有可撤销的已发布记录"}

    revoked_count = 0
    revoked_points = 0
    # 同一次请求内避免同一条积分流水被两条获奖记录重复扣回
    consumed_point_ids: set[int] = set()

    for award in awards:
        conditions = [
            RecognitionPoints.user_id == award.user_id,
            RecognitionPoints.award_type == award.award_type,
            # 月度按月份、季度按季度定位；年度两者都为空，靠分值与时间倒序兜底
            RecognitionPoints.related_month == award.award_month
            if award.award_month
            else RecognitionPoints.related_month.is_(None),
            RecognitionPoints.related_quarter == award.award_quarter
            if award.award_quarter
            else RecognitionPoints.related_quarter.is_(None),
        ]
        if award.points_awarded is not None:
            conditions.append(RecognitionPoints.point_change == award.points_awarded)
        if consumed_point_ids:
            conditions.append(RecognitionPoints.id.notin_(consumed_point_ids))

        point_result = await db.execute(
            select(RecognitionPoints)
            .where(*conditions)
            .order_by(RecognitionPoints.created_at.desc(), RecognitionPoints.id.desc())
            .limit(1)
        )
        point_record = point_result.scalar_one_or_none()

        if point_record:
            consumed_point_ids.add(point_record.id)
            user_result = await db.execute(select(User).where(User.id == award.user_id))
            target_user = user_result.scalar_one_or_none()
            if target_user:
                target_user.recognition_score = max(
                    0, (target_user.recognition_score or 0) - point_record.point_change
                )
            revoked_points += point_record.point_change
            await db.delete(point_record)

        award.published = False
        revoked_count += 1

    await db.flush()

    skipped = len(body.award_ids) - revoked_count
    message = f"已撤销 {revoked_count} 条获奖记录，扣回积分 {revoked_points} 分"
    if skipped > 0:
        message += f"；另有 {skipped} 条未发布记录已跳过"
    return {
        "code": 0,
        "data": {
            "message": message,
            "revoked_count": revoked_count,
            "revoked_points": revoked_points,
        },
    }


@router.get("/awards/results")
async def get_award_results(
    year: Optional[int] = Query(None),
    month: Optional[str] = Query(None),
    type: Optional[list[str]] = Query(None),
    published: Optional[bool] = Query(None),
    mine: bool = Query(False, description="仅返回当前登录人的获奖记录"),
    user_id: str = Depends(require_specialist_or_manager),
    db: AsyncSession = Depends(get_db),
):
    """获取评选结果."""
    conditions = []
    if year:
        conditions.append(RecognitionAward.award_year == year)
    if month:
        conditions.append(RecognitionAward.award_month == month)
    if type:
        conditions.append(RecognitionAward.award_type.in_(type))
    if published is not None:
        conditions.append(RecognitionAward.published == published)
    if mine:
        conditions.append(RecognitionAward.user_id == user_id)

    result = await db.execute(
        select(RecognitionAward)
        .where(*conditions)
        .order_by(RecognitionAward.created_at.desc())
    )
    awards = result.scalars().all()

    user_ids = list(set(a.user_id for a in awards))
    names = await _get_user_names(db, user_ids)

    data = []
    for a in awards:
        data.append({
            "id": a.id,
            "user_id": a.user_id,
            "user_name": names.get(a.user_id, a.user_id),
            "award_type": a.award_type,
            "award_name": a.award_name,
            "rank": a.rank,
            "score": float(a.score) if a.score is not None else None,
            "points_awarded": a.points_awarded,
            "award_month": a.award_month,
            "award_quarter": a.award_quarter,
            "award_year": a.award_year,
            "certificate_url": a.certificate_url,
            "published": a.published,
            "created_at": a.created_at,
        })

    return {"code": 0, "data": data}


@router.get("/awards/{award_id}/score-breakdown")
async def get_award_score_breakdown(
    award_id: int,
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """季度获奖记录的得分明细（按当前计分口径重新计算，便于管理员核对）."""
    result = await db.execute(
        select(RecognitionAward).where(RecognitionAward.id == award_id)
    )
    award = result.scalar_one_or_none()
    if not award:
        return {"code": 1, "message": "获奖记录不存在"}
    if award.award_type not in QUARTERLY_AWARD_TYPES:
        return {"code": 1, "message": "仅季度奖项支持得分明细"}

    quarter = None
    if award.award_quarter and "-Q" in award.award_quarter:
        quarter_text = award.award_quarter.split("-Q", 1)[1]
        if quarter_text.isdigit():
            quarter = int(quarter_text)

    sub_result = await db.execute(
        select(RecognitionSubmission)
        .where(
            RecognitionSubmission.submission_type == award.award_type,
            RecognitionSubmission.applicant_id == award.user_id,
            RecognitionSubmission.quarter == quarter,
            RecognitionSubmission.year == award.award_year,
            RecognitionSubmission.status == "approved",
        )
        .order_by(RecognitionSubmission.created_at.desc())
        .limit(1)
    )
    submission = sub_result.scalar_one_or_none()

    criteria_result = await db.execute(
        select(RecognitionScoringCriteria)
        .where(
            RecognitionScoringCriteria.award_type == award.award_type,
            RecognitionScoringCriteria.is_active == True,
        )
        .order_by(RecognitionScoringCriteria.sort_order)
    )
    criteria = criteria_result.scalars().all()

    custom_points = int(await get_rule_value(db, "quarterly_custom_points", "10"))

    content = {}
    if submission and submission.content_json:
        try:
            content = json.loads(submission.content_json) if isinstance(submission.content_json, str) else submission.content_json
        except (json.JSONDecodeError, TypeError):
            content = {}

    review_score = submission.review_score if submission else None
    computed_score, items = score_quarterly_content(content, criteria, review_score, custom_points)

    names = await _get_user_names(db, [award.user_id])
    return {
        "code": 0,
        "data": {
            "award_id": award.id,
            "award_type": award.award_type,
            "award_name": AWARD_TYPE_MAP.get(award.award_type, award.award_name),
            "award_quarter": award.award_quarter,
            "user_name": names.get(award.user_id, award.user_id),
            "submission_id": submission.id if submission else None,
            "custom_points": custom_points,
            "review_score": review_score,
            "computed_score": computed_score,
            "saved_score": float(award.score) if award.score is not None else None,
            "items": items,
        },
    }


@router.get("/ranking")
async def get_ranking_page(
    year: Optional[int] = Query(None),
    month: Optional[str] = Query(None),
    user_id: str = Depends(require_specialist_or_manager),
    db: AsyncSession = Depends(get_db),
):
    """认可排行页面完整数据."""
    now = datetime.now()
    if not year:
        year = now.year
    if not month:
        month = f"{now.year}-{now.month:02d}"

    # 积分排行
    ranking_result = await db.execute(
        select(User)
        .where(User.recognition_role == "specialist")
        .order_by(User.recognition_score.desc())
    )
    specialists = ranking_result.scalars().all()
    points_ranking = []
    for rank, sp in enumerate(specialists, 1):
        score = sp.recognition_score or 0
        level_info = get_level_info(score)
        points_ranking.append({
            "rank": rank,
            "user_id": sp.id,
            "user_name": sp.real_name or sp.id,
            "total_score": score,
            "level": level_info["level"],
            "level_icon": level_info["level_icon"],
        })

    # 月度微光之星
    monthly_stars = None
    star_result = await db.execute(
        select(RecognitionAward).where(
            RecognitionAward.award_type == "monthly_star",
            RecognitionAward.award_month == month,
            RecognitionAward.published == True,
        ).order_by(RecognitionAward.rank)
    )
    star_awards = star_result.scalars().all()
    if star_awards:
        user_ids = list(set(a.user_id for a in star_awards))
        names = await _get_user_names(db, user_ids)
        monthly_stars = []
        for a in star_awards:
            monthly_stars.append({
                "id": a.id, "user_id": a.user_id,
                "user_name": names.get(a.user_id, a.user_id),
                "award_type": a.award_type, "award_name": a.award_name,
                "rank": a.rank, "score": float(a.score) if a.score else None,
                "points_awarded": a.points_awarded, "award_month": a.award_month,
                "award_quarter": a.award_quarter, "award_year": a.award_year,
                "certificate_url": a.certificate_url, "published": a.published,
                "created_at": a.created_at,
            })

    # 月度销圈人气王
    monthly_mvp = None
    mvp_result = await db.execute(
        select(RecognitionAward).where(
            RecognitionAward.award_type == "monthly_mvp",
            RecognitionAward.award_month == month,
            RecognitionAward.published == True,
        ).order_by(RecognitionAward.rank)
    )
    mvp_awards = mvp_result.scalars().all()
    if mvp_awards:
        user_ids = list(set(a.user_id for a in mvp_awards))
        names = await _get_user_names(db, user_ids)
        monthly_mvp = []
        for a in mvp_awards:
            monthly_mvp.append({
                "id": a.id, "user_id": a.user_id,
                "user_name": names.get(a.user_id, a.user_id),
                "award_type": a.award_type, "award_name": a.award_name,
                "rank": a.rank, "score": float(a.score) if a.score else None,
                "points_awarded": a.points_awarded, "award_month": a.award_month,
                "award_quarter": a.award_quarter, "award_year": a.award_year,
                "certificate_url": a.certificate_url, "published": a.published,
                "created_at": a.created_at,
            })

    # 季度奖项（仅 3/6/9/12 月）
    current_month = int(month.split("-")[1])
    quarterly_awards = None
    if current_month in (3, 6, 9, 12):
        quarter = current_month // 3
        q_result = await db.execute(
            select(RecognitionAward).where(
                RecognitionAward.award_type.in_(QUARTERLY_AWARD_TYPES),
                RecognitionAward.award_quarter == f"{year}-Q{quarter}",
                RecognitionAward.published == True,
            ).order_by(RecognitionAward.award_type, RecognitionAward.rank)
        )
        q_awards = q_result.scalars().all()
        if q_awards:
            user_ids = list(set(a.user_id for a in q_awards))
            names = await _get_user_names(db, user_ids)
            quarterly_awards = []
            for a in q_awards:
                quarterly_awards.append({
                    "id": a.id, "user_id": a.user_id,
                    "user_name": names.get(a.user_id, a.user_id),
                    "award_type": a.award_type, "award_name": a.award_name,
                    "rank": a.rank, "score": float(a.score) if a.score else None,
                    "points_awarded": a.points_awarded, "award_month": a.award_month,
                    "award_quarter": a.award_quarter, "award_year": a.award_year,
                    "certificate_url": a.certificate_url, "published": a.published,
                    "created_at": a.created_at,
                })

    return {
        "code": 0,
        "data": {
            "year": year,
            "month": month,
            "points_ranking": points_ranking,
            "monthly_stars": monthly_stars,
            "monthly_mvp": monthly_mvp,
            "quarterly_awards": quarterly_awards,
            "annual_awards": None,
        },
    }


# ═══════════════════════════════════════════════════════════════════════════
# 规则配置
# ═══════════════════════════════════════════════════════════════════════════

@router.get("/rules")
async def get_rules(
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """获取所有规则配置."""
    result = await db.execute(select(RecognitionRulesConfig).order_by(RecognitionRulesConfig.rule_key))
    rules = result.scalars().all()
    return {
        "code": 0,
        "data": [
            {
                "id": r.id,
                "rule_key": r.rule_key,
                "rule_value": r.rule_value,
                "description": r.description,
                "updated_by": r.updated_by,
                "updated_at": r.updated_at,
            }
            for r in rules
        ],
    }


@router.put("/rules/{rule_key}")
async def update_rule(
    rule_key: str,
    body: RuleConfigUpdate,
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """修改规则配置."""
    result = await db.execute(
        select(RecognitionRulesConfig).where(RecognitionRulesConfig.rule_key == rule_key)
    )
    rule = result.scalar_one_or_none()
    if not rule:
        return {"code": 1, "message": "规则不存在"}

    rule.rule_value = body.rule_value
    if body.description is not None:
        rule.description = body.description
    rule.updated_by = user_id
    rule.updated_at = datetime.now(timezone.utc)

    await db.flush()
    return {"code": 0, "data": {"message": "规则更新成功"}}


# ═══════════════════════════════════════════════════════════════════════════
# 评分标准管理
# ═══════════════════════════════════════════════════════════════════════════

@router.get("/scoring-criteria")
async def get_scoring_criteria(
    award_type: Optional[str] = Query(None, description="按奖项类型筛选"),
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """获取评分标准列表."""
    conditions = []
    if award_type:
        conditions.append(RecognitionScoringCriteria.award_type == award_type)

    result = await db.execute(
        select(RecognitionScoringCriteria)
        .where(*conditions)
        .order_by(RecognitionScoringCriteria.award_type, RecognitionScoringCriteria.sort_order)
    )
    criteria = result.scalars().all()

    return {
        "code": 0,
        "data": [
            {
                "id": c.id, "award_type": c.award_type,
                "item_name": c.item_name, "item_key": c.item_key,
                "item_type": c.item_type, "item_placeholder": c.item_placeholder,
                "item_help_text": c.item_help_text, "allow_multiple": c.allow_multiple,
                "points_per_unit": c.points_per_unit, "unit_description": c.unit_description,
                "max_points": c.max_points, "sort_order": c.sort_order,
                "is_active": c.is_active, "created_at": c.created_at, "updated_at": c.updated_at,
            }
            for c in criteria
        ],
    }


@router.post("/scoring-criteria")
async def create_scoring_criteria(
    body: ScoringCriteriaCreate,
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """新增评分标准项."""
    if body.award_type not in QUARTERLY_AWARD_TYPES:
        return {"code": 1, "message": f"无效的奖项类型: {body.award_type}"}

    criteria = RecognitionScoringCriteria(
        award_type=body.award_type,
        item_name=body.item_name,
        item_key=body.item_key,
        item_type=body.item_type,
        item_placeholder=body.item_placeholder,
        item_help_text=body.item_help_text,
        allow_multiple=body.allow_multiple,
        points_per_unit=body.points_per_unit,
        unit_description=body.unit_description,
        max_points=body.max_points,
        sort_order=body.sort_order,
        is_active=body.is_active,
    )
    db.add(criteria)
    await db.flush()
    await db.refresh(criteria)

    return {"code": 0, "data": {"id": criteria.id, "message": "评分标准创建成功"}}


@router.put("/scoring-criteria/{criteria_id}")
async def update_scoring_criteria(
    criteria_id: int,
    body: ScoringCriteriaUpdate,
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """修改评分标准项."""
    result = await db.execute(
        select(RecognitionScoringCriteria).where(RecognitionScoringCriteria.id == criteria_id)
    )
    criteria = result.scalar_one_or_none()
    if not criteria:
        return {"code": 1, "message": "评分标准不存在"}

    update_data = body.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        setattr(criteria, key, value)

    await db.flush()
    return {"code": 0, "data": {"message": "评分标准更新成功"}}


@router.delete("/scoring-criteria/{criteria_id}")
async def delete_scoring_criteria(
    criteria_id: int,
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """删除评分标准项."""
    result = await db.execute(
        select(RecognitionScoringCriteria).where(RecognitionScoringCriteria.id == criteria_id)
    )
    criteria = result.scalar_one_or_none()
    if not criteria:
        return {"code": 1, "message": "评分标准不存在"}

    await db.delete(criteria)
    await db.flush()
    return {"code": 0, "data": {"message": "评分标准删除成功"}}


# ═══════════════════════════════════════════════════════════════════════════
# 用户管理
# ═══════════════════════════════════════════════════════════════════════════

@router.get("/nominees")
async def get_nominee_candidates(
    user_id: str = Depends(require_specialist_or_manager),
    db: AsyncSession = Depends(get_db),
):
    """微光提名候选人员列表（非分销商角色的内部同事）."""
    result = await db.execute(
        select(User)
        .where(User.recognition_role.in_(["sales", "specialist", "manager"]))
        .order_by(User.real_name)
    )
    users = result.scalars().all()
    return {
        "code": 0,
        "data": [
            {
                "id": u.id,
                "real_name": u.real_name or u.id,
                "company": u.company,
                "recognition_role": u.recognition_role,
            }
            for u in users
        ],
    }


@router.get("/users")
async def get_recognition_users(
    role: Optional[str] = Query(None, description="按角色筛选"),
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """获取认可计划用户列表."""
    conditions = [User.recognition_role != "distributor"]
    if role:
        conditions.append(User.recognition_role == role)

    result = await db.execute(
        select(User).where(*conditions).order_by(User.recognition_score.desc())
    )
    users = result.scalars().all()

    return {
        "code": 0,
        "data": [
            {
                "id": u.id,
                "real_name": u.real_name,
                "company": u.company,
                "recognition_role": u.recognition_role,
                "recognition_score": u.recognition_score or 0,
            }
            for u in users
        ],
    }


@router.put("/users/{target_user_id}/role")
async def update_user_role(
    target_user_id: str,
    body: RoleUpdateRequest,
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """修改用户角色."""
    if body.recognition_role not in VALID_ROLES:
        return {"code": 1, "message": f"无效的角色: {body.recognition_role}"}

    result = await db.execute(select(User).where(User.id == target_user_id))
    user = result.scalar_one_or_none()
    if not user:
        return {"code": 1, "message": "用户不存在"}

    user.recognition_role = body.recognition_role
    await db.flush()
    return {"code": 0, "data": {"message": "角色更新成功"}}


# ═══════════════════════════════════════════════════════════════════════════
# 数据导出（后台「数据导出」Tab）
# ═══════════════════════════════════════════════════════════════════════════

SUBMISSION_STATUS_LABELS = {
    "draft": "草稿",
    "submitted": "待审核",
    "approved": "已通过",
    "rejected": "已驳回",
}

NOMINATION_FIELD_LABELS = {
    "nominee_id": "被提名人",
    "event_description": "事迹描述",
    "positive_impact": "正向影响",
}


def _format_submission_content(content, item_names: dict, nominee_names: dict) -> str:
    """把申报内容 JSON 转成 Excel 可读文本（预定义项用评分标准中文名）."""
    if not isinstance(content, dict):
        return "" if content is None else str(content)

    parts: list[str] = []
    predefined = content.get("predefined")
    if isinstance(predefined, dict):
        for key, value in predefined.items():
            label = item_names.get(key, key)
            if isinstance(value, bool):
                if value:
                    parts.append(f"{label}：已勾选")
                continue
            if isinstance(value, list):
                items = [str(v).strip() for v in value if str(v or "").strip()]
                if items:
                    parts.append(f"{label}：" + "；".join(items))
                continue
            text = str(value or "").strip()
            if text:
                parts.append(f"{label}：{text}")

        custom = content.get("custom")
        if isinstance(custom, list):
            for item in custom:
                if isinstance(item, dict):
                    name = str(item.get("name") or "").strip()
                    desc = str(item.get("description") or "").strip()
                    if name or desc:
                        parts.append(f"自定义-{name or '未命名'}：{desc}")
                elif str(item or "").strip():
                    parts.append(f"自定义：{str(item).strip()}")
        return "；".join(parts)

    # 微光提名：扁平结构（nominee_id / event_description / positive_impact）
    for key, value in content.items():
        label = NOMINATION_FIELD_LABELS.get(key, key)
        if key == "nominee_id":
            nominee_id = str(value or "").strip()
            if nominee_id:
                parts.append(f"{label}：{nominee_names.get(nominee_id, nominee_id)}（{nominee_id}）")
            continue
        if isinstance(value, list):
            items = [str(v).strip() for v in value if str(v or "").strip()]
            if items:
                parts.append(f"{label}：" + "；".join(items))
            continue
        text = str(value or "").strip()
        if text:
            parts.append(f"{label}：{text}")
    return "；".join(parts)


def _style_export_sheet(sheet) -> None:
    """统一导出 Excel 的样式：表头加粗、冻结首行、筛选、自适应列宽."""
    from openpyxl.styles import Font

    for cell in sheet[1]:
        cell.font = Font(bold=True)
    sheet.auto_filter.ref = sheet.dimensions
    sheet.freeze_panes = "A2"
    for column_cells in sheet.columns:
        max_length = max(len(str(cell.value or "")) for cell in column_cells)
        sheet.column_dimensions[column_cells[0].column_letter].width = min(max(max_length + 2, 10), 40)


def _export_response(workbook, filename: str) -> StreamingResponse:
    stream = BytesIO()
    workbook.save(stream)
    stream.seek(0)
    return StreamingResponse(
        stream,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/submissions/export")
async def export_submissions(
    month: Optional[str] = Query(None, description="申报月份，如 2026-09；不传则导出全部"),
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """导出申报（提名）记录 Excel."""
    from openpyxl import Workbook

    conditions = []
    if month:
        conditions.append(RecognitionSubmission.submission_month == month)

    result = await db.execute(
        select(RecognitionSubmission)
        .where(*conditions)
        .order_by(RecognitionSubmission.created_at.desc())
    )
    submissions = result.scalars().all()

    user_ids = {s.applicant_id for s in submissions}
    contents = []
    for s in submissions:
        try:
            contents.append(json.loads(s.content_json) if isinstance(s.content_json, str) else s.content_json)
        except (json.JSONDecodeError, TypeError):
            contents.append({})

    nominee_ids = set()
    target_ids = set()
    for content in contents:
        if isinstance(content, dict):
            nominee_id = str(content.get("nominee_id") or "").strip()
            if nominee_id:
                nominee_ids.add(nominee_id)
            target_id = str(content.get("target_user_id") or "").strip()
            if target_id:
                target_ids.add(target_id)

    names = await _get_user_names(
        db,
        list(user_ids | nominee_ids | target_ids | {s.reviewed_by for s in submissions if s.reviewed_by}),
    )

    types = {s.submission_type for s in submissions}
    item_names: dict[str, dict] = {}
    if types:
        criteria_result = await db.execute(
            select(RecognitionScoringCriteria).where(RecognitionScoringCriteria.award_type.in_(types))
        )
        for criterion in criteria_result.scalars().all():
            item_names.setdefault(criterion.award_type, {})[criterion.item_key] = criterion.item_name

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "申报记录"
    sheet.append([
        "申报ID", "申报人", "申报对象", "申报类型", "被提名人", "状态",
        "季度", "年度", "申报月份", "审核人", "审核时间", "审核评分", "审核意见",
        "申报内容", "提交时间",
    ])

    for sub, content in zip(submissions, contents):
        nominee_text = ""
        target_text = ""
        if isinstance(content, dict):
            nominee_id = str(content.get("nominee_id") or "").strip()
            if nominee_id:
                nominee_text = f"{names.get(nominee_id, nominee_id)}（{nominee_id}）"
            target_id = str(content.get("target_user_id") or "").strip()
            if target_id:
                target_text = names.get(target_id, target_id)
                if target_id != sub.applicant_id:
                    target_text += "（代报）"

        sheet.append([
            sub.id,
            names.get(sub.applicant_id, sub.applicant_id),
            target_text,
            SUBMISSION_TYPE_MAP.get(sub.submission_type, sub.submission_type),
            nominee_text,
            SUBMISSION_STATUS_LABELS.get(sub.status, sub.status),
            f"Q{sub.quarter}" if sub.quarter else "",
            sub.year or "",
            sub.submission_month or "",
            names.get(sub.reviewed_by, sub.reviewed_by) if sub.reviewed_by else "",
            sub.reviewed_at.strftime("%Y-%m-%d %H:%M:%S") if sub.reviewed_at else "",
            sub.review_score if sub.review_score is not None else "",
            sub.review_comment or "",
            _format_submission_content(content, item_names.get(sub.submission_type, {}), names),
            sub.created_at.strftime("%Y-%m-%d %H:%M:%S") if sub.created_at else "",
        ])

    _style_export_sheet(sheet)
    return _export_response(workbook, f"申报记录-{month or '全部'}.xlsx")


@router.get("/points/export")
async def export_points(
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """导出积分明细 Excel."""
    from openpyxl import Workbook

    result = await db.execute(
        select(RecognitionPoints).order_by(RecognitionPoints.created_at.desc())
    )
    points = result.scalars().all()

    names = await _get_user_names(db, [p.user_id for p in points])

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "积分明细"
    sheet.append(["记录ID", "用户", "积分变动", "变动原因", "关联奖项", "关联月份", "关联季度", "时间"])

    total = 0
    for p in points:
        total += p.point_change
        sheet.append([
            p.id,
            names.get(p.user_id, p.user_id),
            p.point_change,
            p.reason,
            AWARD_TYPE_MAP.get(p.award_type, p.award_type) if p.award_type else "",
            p.related_month or "",
            p.related_quarter or "",
            p.created_at.strftime("%Y-%m-%d %H:%M:%S") if p.created_at else "",
        ])

    sheet.append(["合计", "", total, "", "", "", "", ""])

    _style_export_sheet(sheet)
    return _export_response(workbook, f"积分明细-{datetime.now().strftime('%Y-%m-%d')}.xlsx")


@router.get("/awards/export")
async def export_awards(
    year: Optional[int] = Query(None, description="获奖年度，不传则导出全部"),
    user_id: str = Depends(require_manager),
    db: AsyncSession = Depends(get_db),
):
    """导出获奖记录 Excel."""
    from openpyxl import Workbook

    conditions = []
    if year:
        conditions.append(RecognitionAward.award_year == year)

    result = await db.execute(
        select(RecognitionAward)
        .where(*conditions)
        .order_by(RecognitionAward.award_year.desc(), RecognitionAward.created_at.desc())
    )
    awards = result.scalars().all()

    names = await _get_user_names(db, [a.user_id for a in awards])

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "获奖记录"
    sheet.append([
        "获奖ID", "获奖人", "奖项类型", "奖项名称", "名次",
        "得分", "获得积分", "获奖月份", "获奖季度", "年度", "发布状态", "创建时间",
    ])

    for a in awards:
        sheet.append([
            a.id,
            names.get(a.user_id, a.user_id),
            AWARD_TYPE_MAP.get(a.award_type, a.award_type),
            a.award_name,
            a.rank if a.rank is not None else "",
            float(a.score) if a.score is not None else "",
            a.points_awarded,
            a.award_month or "",
            a.award_quarter or "",
            a.award_year,
            "已发布" if a.published else "未发布",
            a.created_at.strftime("%Y-%m-%d %H:%M:%S") if a.created_at else "",
        ])

    _style_export_sheet(sheet)
    return _export_response(workbook, f"获奖记录-{year or '全部'}.xlsx")