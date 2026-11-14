"""知识库授权服务（B1 + B2-A）。

- can_access：授权检查（B2-A 起校验用户启用状态）。admin 依据数据库中的角色全局放行，
  member 需 read 授权行。尚未接入 chat/search/files/chunks 业务调用链（属 B2-B）。
- grant_read / revoke / list_by_collection / list_by_user：授权管理能力，管理员接口专用。

授权关系以数据库记录为准，不缓存、不写入 JWT。
"""
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.dao.collection_dao import CollectionDAO
from src.dao.user_collection_dao import UserCollectionDAO
from src.dao.user_dao import UserDAO
from src.models.collection import Collection
from src.models.user_collection import UserCollection
from src.utils.logger import get_logger

logger = get_logger(__name__)


class AccessResult:
    """can_access 的明确可区分结果。"""

    def __init__(self, allowed: bool, reason: str):
        self.allowed = allowed
        self.reason = reason

    def __repr__(self):
        return f"AccessResult(allowed={self.allowed}, reason={self.reason})"


class CollectionAuthService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.user_dao = UserDAO(db)
        self.collection_dao = CollectionDAO(db)
        self.grant_dao = UserCollectionDAO(db)

    async def can_access(self, user_id: str, collection_id) -> AccessResult:
        """检查用户对知识库的读取权限（B2-A 顺序：用户 → 状态 → 知识库 → 角色 → 授权）。

        - 用户不存在 -> (False, "user_not_found")
        - 用户已停用（status != 1）-> (False, "user_disabled")
        - 知识库不存在 -> (False, "collection_not_found")
        - 数据库角色为 admin（启用）-> (True, "admin")，不要求授权记录
        - member 存在 permission=read 的授权行 -> (True, "granted")
        - 其余（无授权行 / 只有 write/manage / 未知 role）-> (False, "no_read_grant")

        write/manage 是数据库预留值，不作为读取放行依据；未知 role 与无授权同样拒绝。
        """
        user = await self.user_dao.get_by_primary_key(user_id)
        if user is None:
            return AccessResult(False, "user_not_found")
        if user.status != 1:
            return AccessResult(False, "user_disabled")

        collection = await self.collection_dao.get_by_primary_key(collection_id)
        if collection is None:
            return AccessResult(False, "collection_not_found")

        if user.role == "admin":
            return AccessResult(True, "admin")

        grant = await self.grant_dao.find(user_id, collection_id)
        if grant is not None and grant.permission == "read":
            return AccessResult(True, "granted")
        return AccessResult(False, "no_read_grant")

    async def grant_read(self, user_id: str, collection_id: UUID) -> bool:
        """幂等授予 read。True=新建授权，False=已存在授权。"""
        return await self.grant_dao.grant_read(user_id, collection_id)

    async def revoke(self, user_id: str, collection_id: UUID) -> bool:
        """撤销授权。True=已删除，False=本无记录。"""
        return await self.grant_dao.revoke(user_id, collection_id)

    async def list_by_collection(self, collection_id: UUID) -> list[UserCollection]:
        return await self.grant_dao.list_by_collection(collection_id)

    async def list_by_user(self, user_id: str) -> list[UserCollection]:
        return await self.grant_dao.list_by_user(user_id)

    async def list_accessible(self, user_id: str) -> list[Collection]:
        """当前用户可访问的知识库列表（B3-B1）。

        - 用户不存在或已停用 -> 空列表（不泄露任何信息）。
        - admin（数据库角色、启用状态）-> 全部真实存在的知识库。
        - member -> user_collection 中 read 授权的知识库，JOIN 一次查询完成，
          不对每个知识库循环执行 SQL；无缓存，授权实时生效。
        """
        user = await self.user_dao.get_by_primary_key(user_id)
        if user is None or user.status != 1:
            return []
        if user.role == "admin":
            return await self.collection_dao.get_all()

        stmt = (
            select(Collection)
            .join(UserCollection, UserCollection.collection_id == Collection.uuid)
            .where(
                UserCollection.user_id == user_id,
                UserCollection.permission == "read",
            )
            .order_by(Collection.create_time)
        )
        result = await self.db.execute(stmt)
        return result.scalars().all()
