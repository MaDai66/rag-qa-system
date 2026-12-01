"""成绩 RBAC 业务层：权限定义、授权/撤销、管理页查询。

事务约定：grant/revoke 与审计写入在同一事务提交；失败整体回滚。
"""
from sqlalchemy.ext.asyncio import AsyncSession

from src.dao.score_permission_dao import ScorePermissionDAO
from src.utils.logger import get_logger

logger = get_logger(__name__)

# 六种固定权限码：权限与代码行为强绑定，不建权限定义表
SCORE_PERMISSIONS: dict[str, str] = {
    "score:personal": "查询本人各学期成绩",
    "score:gpa_trend": "查询本人 GPA 趋势",
    "score:ranking_trend": "查询本人排名趋势",
    "score:rankings": "查看脱敏后的全校排名榜",
    "score:stats": "查看成绩统计",
    "score:cross_student": "查询其他学生的成绩",
}
ALL_SCORE_PERMISSIONS = frozenset(SCORE_PERMISSIONS)
DEFAULT_STUDENT_PERMISSIONS = (
    "score:personal",
    "score:gpa_trend",
    "score:ranking_trend",
)

DEFAULT_PAGE_LIMIT = 50
MAX_PAGE_LIMIT = 200


class ScorePermissionError(Exception):
    """权限管理业务异常基类。"""
    status_code = 400


class InvalidPermission(ScorePermissionError):
    status_code = 400


class PermissionTargetNotFound(ScorePermissionError):
    status_code = 404


class PermissionTargetIsAdmin(ScorePermissionError):
    status_code = 400


def clamp_limit(limit: int | None) -> int:
    if not limit or limit <= 0:
        return DEFAULT_PAGE_LIMIT
    return min(int(limit), MAX_PAGE_LIMIT)


class ScorePermissionService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.dao = ScorePermissionDAO(db)

    # ---------- 管理 ----------
    async def grant_permission(self, target_user_id: str, permission: str,
                               operator_id: str, reason: str | None = None) -> bool:
        """True=本次新建，False=已存在（幂等）。"""
        if permission not in SCORE_PERMISSIONS:
            raise InvalidPermission(f"未知权限码：{permission}")
        target = await self.dao.get_user_row(target_user_id)
        if target is None:
            raise PermissionTargetNotFound("目标用户不存在")
        if target["role"] == "admin":
            raise PermissionTargetIsAdmin("admin 默认拥有全部成绩权限，无需授权")
        try:
            created = await self.dao.insert_permission(target_user_id, permission, operator_id)
            if created:
                await self.dao.add_permission_audit(
                    target_user_id, permission, "grant", operator_id, reason)
            await self.db.commit()
            return created
        except Exception:
            await self.db.rollback()
            raise

    async def revoke_permission(self, target_user_id: str, permission: str,
                                operator_id: str, reason: str | None = None) -> bool:
        """True=本次删除，False=本来就没有（幂等）。"""
        if permission not in SCORE_PERMISSIONS:
            raise InvalidPermission(f"未知权限码：{permission}")
        target = await self.dao.get_user_row(target_user_id)
        if target is None:
            raise PermissionTargetNotFound("目标用户不存在")
        if target["role"] == "admin":
            raise PermissionTargetIsAdmin("admin 默认拥有全部成绩权限，无需授权")
        try:
            revoked = await self.dao.delete_permission(target_user_id, permission)
            if revoked:
                await self.dao.add_permission_audit(
                    target_user_id, permission, "revoke", operator_id, reason)
            await self.db.commit()
            return revoked
        except Exception:
            await self.db.rollback()
            raise

    # ---------- 查询 ----------
    async def list_users(self, query: str | None, limit: int | None,
                         offset: int) -> dict:
        lim = clamp_limit(limit)
        total = await self.dao.count_permission_users(query)
        items = await self.dao.list_permission_users(query, lim, max(offset, 0))
        return {"total": total, "items": items}

    async def user_detail(self, user_id: str) -> dict | None:
        user = await self.dao.get_user_row(user_id)
        if user is None:
            return None
        return {
            "user": user,
            "bound_student_id": await self.dao.get_bound_student_id(user_id),
            "permissions": await self.dao.get_user_permissions(user_id),
            "legacy_score_access": await self.dao.get_legacy_score_access(user_id),
            "audit": await self.dao.list_permission_audit(user_id, 50, 0),
        }

    async def list_audit(self, user_id: str | None, limit: int | None,
                         offset: int) -> dict:
        lim = clamp_limit(limit)
        total = await self.dao.count_permission_audit(user_id)
        items = await self.dao.list_permission_audit(user_id, lim, max(offset, 0))
        return {"total": total, "items": items}

    @staticmethod
    def catalog() -> list[dict]:
        return [{"code": code, "label": label}
                for code, label in SCORE_PERMISSIONS.items()]
