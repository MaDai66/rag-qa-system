"""成绩 RBAC 权限依赖（每次请求实时查库，不做跨请求缓存）。

关键点：
- 带 {student_id} 的路由必须使用 require_score_student_access；
  依赖参数名必须与路由路径参数完全一致（student_id），否则 FastAPI
  会把它当作缺失的 query 参数，导致 422。
- admin 全量放行，不要求绑定学号，也不要求权限行。
- 本人判定：score_student_bindings 中的 student_id 与路径参数相等。
- 他人查询：端点权限 AND score:cross_student。
"""
from fastapi import Depends, HTTPException, Path
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.security import CurrentUser, get_current_user
from src.dao.score_permission_dao import ScorePermissionDAO
from src.db.pg_db import get_db
from src.services.score_permission_service import ALL_SCORE_PERMISSIONS

DENY_MESSAGE = "无权查询成绩数据"


async def get_score_permission_set(
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> frozenset[str]:
    if user.role == "admin":
        return ALL_SCORE_PERMISSIONS
    rows = await ScorePermissionDAO(db).get_user_permissions(user.id)
    return frozenset(rows)


async def get_bound_student_id(db: AsyncSession, user_id: str) -> str | None:
    return await ScorePermissionDAO(db).get_bound_student_id(user_id)


def require_score_permission(permission: str):
    async def dependency(
        user: CurrentUser = Depends(get_current_user),
        perms: frozenset[str] = Depends(get_score_permission_set),
    ) -> CurrentUser:
        if user.role == "admin":
            return user
        if permission not in perms:
            raise HTTPException(status_code=403, detail=DENY_MESSAGE)
        return user

    return dependency


def require_any_score_permission():
    async def dependency(
        user: CurrentUser = Depends(get_current_user),
        perms: frozenset[str] = Depends(get_score_permission_set),
    ) -> CurrentUser:
        if user.role == "admin":
            return user
        if not perms:
            raise HTTPException(status_code=403, detail=DENY_MESSAGE)
        return user

    return dependency


def require_score_student_access(permission: str):
    """带 {student_id} 路径参数的接口专用。参数名必须与路径占位符一致。"""
    async def dependency(
        student_id: str = Path(...),
        user: CurrentUser = Depends(get_current_user),
        db: AsyncSession = Depends(get_db),
        perms: frozenset[str] = Depends(get_score_permission_set),
    ) -> CurrentUser:
        if user.role == "admin":
            return user
        if permission not in perms:
            raise HTTPException(status_code=403, detail=DENY_MESSAGE)
        bound = await get_bound_student_id(db, user.id)
        if bound is not None and bound == student_id:
            return user
        if "score:cross_student" not in perms:
            raise HTTPException(status_code=403, detail=DENY_MESSAGE)
        return user

    return dependency
