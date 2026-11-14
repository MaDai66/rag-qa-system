from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.core.exception_handler import handle_db_exceptions
from src.dao.base_dao import BaseDAO
from src.models.user_collection import UserCollection


class UserCollectionDAO(BaseDAO):
    def __init__(self, db):
        super().__init__(db, UserCollection)

    @handle_db_exceptions
    async def grant_read(self, user_id: str, collection_id: UUID) -> bool:
        """幂等授予 read。

        依赖 uk_user_collection 唯一约束 + ON CONFLICT DO NOTHING：
        并发重复请求也不会产生第二条记录、不会抛唯一冲突异常。
        返回 True=新建授权，False=授权已存在（幂等命中）。
        """
        stmt = (
            pg_insert(UserCollection)
            .values(user_id=user_id, collection_id=collection_id, permission="read")
            .on_conflict_do_nothing(constraint="uk_user_collection")
            .returning(UserCollection.id)
        )
        result = await self.db.execute(stmt)
        await self.db.commit()
        return result.scalar_one_or_none() is not None

    @handle_db_exceptions
    async def revoke(self, user_id: str, collection_id: UUID) -> bool:
        """撤销授权。返回 True=删除了记录，False=本来就没有记录（幂等，不报错）。"""
        stmt = delete(UserCollection).where(
            UserCollection.user_id == user_id,
            UserCollection.collection_id == collection_id,
        )
        result = await self.db.execute(stmt)
        await self.db.commit()
        return result.rowcount > 0

    @handle_db_exceptions
    async def find(self, user_id: str, collection_id: UUID):
        stmt = select(UserCollection).where(
            UserCollection.user_id == user_id,
            UserCollection.collection_id == collection_id,
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    @handle_db_exceptions
    async def list_by_collection(self, collection_id: UUID):
        stmt = (
            select(UserCollection)
            .where(UserCollection.collection_id == collection_id)
            .order_by(UserCollection.created_at)
        )
        result = await self.db.execute(stmt)
        return result.scalars().all()

    @handle_db_exceptions
    async def list_by_user(self, user_id: str):
        stmt = (
            select(UserCollection)
            .where(UserCollection.user_id == user_id)
            .order_by(UserCollection.created_at)
        )
        result = await self.db.execute(stmt)
        return result.scalars().all()
