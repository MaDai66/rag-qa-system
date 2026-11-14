import uuid as uuid_lib

from sqlalchemy import delete, select

from src.core.exception_handler import handle_db_exceptions
from src.dao.base_dao import BaseDAO
from src.models.chunk import Chunk
from src.models.collection import Collection
from src.models.embedding import Embedding
from src.models.file import File


class CollectionDAO(BaseDAO):
    def __init__(self, db):
        super().__init__(db, Collection, primary_key="uuid")

    @handle_db_exceptions
    async def delete_cascade(self, collection_id: str) -> list[tuple]:
        """删集合，连同它下面的 embedding / chunk / file 一起删。

        以前只删 collection 一行，file 和 chunk 全留成孤儿：库里越积越多，
        而且这些孤儿块的 file_id 指向一条不存在的集合，永远不会被检索到。

        四条删除放同一个事务里，中间出错整体回滚，不留半套数据。
        返回被删掉的 (file_uuid, file_name)，调用方拿去删磁盘文件。
        """
        cid = uuid_lib.UUID(str(collection_id))

        rows = (await self.db.execute(
            select(File.uuid, File.file_name).where(File.collection_id == cid)
        )).all()

        # embedding 自己带 collection_id，直接按集合删，比绕 file_id 少一次查
        await self.db.execute(delete(Embedding).where(Embedding.collection_id == cid))
        await self.db.execute(delete(Chunk).where(Chunk.file_id.in_(
            select(File.uuid).where(File.collection_id == cid)
        )))
        await self.db.execute(delete(File).where(File.collection_id == cid))
        await self.db.execute(delete(Collection).where(Collection.uuid == cid))
        await self.db.commit()

        return [(r[0], r[1]) for r in rows]
