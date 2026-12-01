"""学生综合测评成绩查询接口（S4）。

权限（RBAC，见 src/core/score_permission_deps.py）：
- admin 默认拥有全部成绩权限，不查权限表
- 普通用户按 score_user_permissions 逐项授权；跨学生查询还需 score:cross_student
- 旧 /access 三个接口仅保留兼容（deprecated，require_db_admin）

数据口径：
- rank_raw  = Excel 原始名次（可能为 NULL，表示源文件未提供）
- calc_rank = 数据库按「同学期+同专业+同年级」RANK() 计算，与 rank_raw 互不覆盖
- 排名/统计类批量结果对姓名、学号做掩码；个人查询返回真名
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.api_contract import APIContract
from src.core.score_algo_guard import require_algo_verified
from src.core.score_permission_deps import (
    require_any_score_permission,
    require_score_permission,
    require_score_student_access,
)
from src.core.security import CurrentUser, require_db_admin
from src.dao.score_dao import ScoreDAO
from src.db.pg_db import get_db
from src.schemas.score_permission_dto import PermissionChangeRequest
from src.services.score_permission_service import (
    ScorePermissionError,
    ScorePermissionService,
)
from src.services.score_service import DEFAULT_LIMIT, MAX_LIMIT, ScoreService
from src.utils.logger import get_logger

logger = get_logger(__name__)

router = APIRouter(tags=["scores"], prefix="/scores")


# ---------- 元数据 ----------
@router.get("/semesters")
async def list_semesters(db: AsyncSession = Depends(get_db),
                         user: CurrentUser = Depends(require_any_score_permission())):
    return APIContract.success(await ScoreService(db).semesters())


@router.get("/major-mappings")
async def list_major_mappings(status: str | None = Query(None, description="pending/approved/rejected"),
                              db: AsyncSession = Depends(get_db),
                              user: CurrentUser = Depends(require_any_score_permission())):
    # 未 approved 的映射不参与归一（participates_in_normalization=false）
    try:
        return APIContract.success(await ScoreService(db).major_mappings(status))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/major-mappings/{mapping_id}")
async def mapping_detail(mapping_id: int, db: AsyncSession = Depends(get_db),
                         user: CurrentUser = Depends(require_any_score_permission())):
    data = await ScoreService(db).mapping_detail(mapping_id)
    if data is None:
        raise HTTPException(status_code=404, detail="映射不存在")
    return APIContract.success(data)


@router.patch("/major-mappings/{mapping_id}")
async def review_mapping(mapping_id: int, payload: dict,
                         db: AsyncSession = Depends(get_db),
                         user: CurrentUser = Depends(require_db_admin)):
    """审核单条映射（仅 admin）。乐观锁：expected_status 与实际不符返回 409。"""
    try:
        result, data = await ScoreService(db).review_mapping(mapping_id, payload, user.id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if result == "not_found":
        raise HTTPException(status_code=404, detail="映射不存在")
    if result == "conflict":
        raise HTTPException(
            status_code=409,
            detail=f"审核状态冲突：当前状态为 {data.get('current_status', '已变更')}，请刷新后重试")
    return APIContract.success(data)


# ---------- 个人查询 ----------
@router.get("/student/{student_id}")
async def get_student_profile(student_id: str, db: AsyncSession = Depends(get_db),
                              user: CurrentUser = Depends(
                                  require_score_student_access("score:personal"))):
    data = await ScoreService(db).student_profile(student_id, user.id)
    if data is None:
        raise HTTPException(status_code=404, detail="未找到该学号的成绩记录")
    return APIContract.success(data)


@router.get("/student/{student_id}/semester/{semester_code}")
async def get_student_semester(student_id: str, semester_code: str,
                               db: AsyncSession = Depends(get_db),
                               user: CurrentUser = Depends(
                                   require_score_student_access("score:personal"))):
    data = await ScoreService(db).student_semester(student_id, semester_code, user.id)
    if data is None:
        raise HTTPException(status_code=404, detail="该学期无该学生成绩记录")
    return APIContract.success(data)


@router.get("/student/{student_id}/gpa-trend")
async def get_gpa_trend(student_id: str, db: AsyncSession = Depends(get_db),
                        user: CurrentUser = Depends(
                            require_score_student_access("score:gpa_trend")),
                        _algo=Depends(require_algo_verified)):
    return APIContract.success(await ScoreService(db).gpa_trend(student_id, user.id))


@router.get("/student/{student_id}/ranking-trend")
async def get_ranking_trend(student_id: str, db: AsyncSession = Depends(get_db),
                            user: CurrentUser = Depends(
                                require_score_student_access("score:ranking_trend")),
                            _algo=Depends(require_algo_verified)):
    return APIContract.success(await ScoreService(db).ranking_trend(student_id, user.id))


@router.get("/student/{student_id}/scholarships")
async def get_scholarships(student_id: str, db: AsyncSession = Depends(get_db),
                           user: CurrentUser = Depends(
                               require_score_student_access("score:personal"))):
    return APIContract.success(await ScoreService(db).scholarships(student_id, user.id))


@router.get("/student/{student_id}/metrics")
async def get_metrics(student_id: str,
                      metrics: str = Query(..., description="逗号分隔，如 total_score,gpa"),
                      db: AsyncSession = Depends(get_db),
                      user: CurrentUser = Depends(
                          require_score_student_access("score:personal"))):
    fields = [f.strip() for f in metrics.split(",") if f.strip()]
    if not fields:
        raise HTTPException(status_code=400, detail="metrics 不能为空")
    try:
        data = await ScoreService(db).metrics(student_id, fields, user.id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return APIContract.success(data)


# ---------- 批量查询 ----------
@router.get("/rankings")
async def get_rankings(semester: str = Query(..., description="如 2025-2026-1"),
                       metric: str = Query("total", description="total 或 gpa"),
                       major: str | None = Query(None),
                       grade: str | None = Query(None),
                       limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
                       offset: int = Query(0, ge=0, le=10000),
                       db: AsyncSession = Depends(get_db),
                       user: CurrentUser = Depends(
                           require_score_permission("score:rankings")),
                       _algo=Depends(require_algo_verified)):
    try:
        data = await ScoreService(db).rankings(semester, metric, user.id,
                                               major, grade, limit, offset)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if data is None:
        raise HTTPException(status_code=404, detail="学期不存在")
    return APIContract.success(data)


@router.get("/stats")
async def get_stats(semester: str = Query(...),
                    field: str = Query(..., description="如 total_score / gpa"),
                    major: str | None = Query(None),
                    grade: str | None = Query(None),
                    db: AsyncSession = Depends(get_db),
                    user: CurrentUser = Depends(
                        require_score_permission("score:stats")),
                    _algo=Depends(require_algo_verified)):
    try:
        data = await ScoreService(db).stats(semester, field, user.id, major, grade)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if data is None:
        raise HTTPException(status_code=404, detail="学期不存在或范围内无数据")
    return APIContract.success(data)


# ---------- 授权管理（仅 admin） ----------
@router.get("/access")
async def list_access(db: AsyncSession = Depends(get_db),
                      user: CurrentUser = Depends(require_db_admin)):
    return APIContract.success(await ScoreDAO(db).list_access())


@router.post("/access")
async def grant_access(payload: dict, db: AsyncSession = Depends(get_db),
                       user: CurrentUser = Depends(require_db_admin)):
    target = str(payload.get("user_id") or "").strip()
    if not target:
        raise HTTPException(status_code=400, detail="user_id 不能为空")
    row = (await db.execute(text(
        'SELECT id, role FROM "user" WHERE id = :uid'), {"uid": target})).first()
    if row is None:
        raise HTTPException(status_code=400, detail="目标用户不存在")
    if row[1] == "admin":
        raise HTTPException(status_code=400, detail="admin 默认拥有成绩查询权限，无需授权")
    dao = ScoreDAO(db)
    created = await dao.grant_access(target, user.id)
    await dao.add_audit(target, "grant", "access", f"by:{user.id}", 1, True)
    await db.commit()
    return APIContract.success({
        "user_id": target,
        "result": "created" if created else "already_authorized",
    })


@router.delete("/access/{user_id}")
async def revoke_access(user_id: str, db: AsyncSession = Depends(get_db),
                        user: CurrentUser = Depends(require_db_admin)):
    dao = ScoreDAO(db)
    revoked = await dao.revoke_access(user_id)
    await dao.add_audit(user_id, "revoke", "access", f"by:{user.id}", 1 if revoked else 0, True)
    await db.commit()
    return APIContract.success({
        "user_id": user_id,
        "revoked": revoked,
        "message": "授权已撤销" if revoked else "未找到授权记录",
    })


# ---------- 成绩 RBAC 权限管理（仅 admin，迁移 0011） ----------
@router.get("/permissions/catalog")
async def permission_catalog(admin: CurrentUser = Depends(require_db_admin)):
    return APIContract.success(ScorePermissionService.catalog())


@router.get("/permissions/users")
async def list_permission_users(
    query: str | None = Query(None, description="姓名/学号/用户ID 模糊搜索"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=10000),
    db: AsyncSession = Depends(get_db),
    admin: CurrentUser = Depends(require_db_admin),
):
    data = await ScorePermissionService(db).list_users(query, limit, offset)
    return APIContract.success(data)


@router.get("/permissions/users/{user_id}")
async def get_permission_user(
    user_id: str,
    db: AsyncSession = Depends(get_db),
    admin: CurrentUser = Depends(require_db_admin),
):
    data = await ScorePermissionService(db).user_detail(user_id)
    if data is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    return APIContract.success(data)


@router.post("/permissions/users/{user_id}/grant")
async def grant_score_permission(
    user_id: str,
    req: PermissionChangeRequest,
    db: AsyncSession = Depends(get_db),
    admin: CurrentUser = Depends(require_db_admin),
):
    try:
        created = await ScorePermissionService(db).grant_permission(
            user_id, req.permission, admin.id, req.reason)
    except ScorePermissionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    return APIContract.success({
        "user_id": user_id,
        "permission": req.permission,
        "result": "created" if created else "already_granted",
    })


@router.post("/permissions/users/{user_id}/revoke")
async def revoke_score_permission(
    user_id: str,
    req: PermissionChangeRequest,
    db: AsyncSession = Depends(get_db),
    admin: CurrentUser = Depends(require_db_admin),
):
    try:
        revoked = await ScorePermissionService(db).revoke_permission(
            user_id, req.permission, admin.id, req.reason)
    except ScorePermissionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    return APIContract.success({
        "user_id": user_id,
        "permission": req.permission,
        "revoked": revoked,
    })


@router.get("/permissions/audit")
async def list_permission_audit(
    user_id: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=10000),
    db: AsyncSession = Depends(get_db),
    admin: CurrentUser = Depends(require_db_admin),
):
    data = await ScorePermissionService(db).list_audit(user_id, limit, offset)
    return APIContract.success(data)
