import os
from uuid import UUID
from jinja2 import Environment, FileSystemLoader

from sqlalchemy import delete, select, text, update
from src.core.exception_handler import handle_db_exceptions
from src.dao.base_dao import BaseDAO
from src.models.chunk import Chunk
from src.models.file import File
from src.utils.sql_template_manager import SQLTemplateManager

class ChunkDAO(BaseDAO):
    def __init__(self, db):
        super().__init__(db, Chunk, primary_key="uuid")
        # self.jinja_env = Environment(loader=FileSystemLoader(os.path.dirname(__file__)))
        self.sql_template_manager = SQLTemplateManager(os.path.dirname(__file__))

    # @handle_db_exceptions
    # async def get_by_uuid(self, uuid: UUID) -> Chunk:
    #     result = await self.db.execute(select(Chunk).where(Chunk.uuid == uuid))
    #     return result.scalar_one_or_none()
    
    @handle_db_exceptions
    async def get_by_file_id(self, file_id: UUID):
        result = await self.db.execute(
                    select(Chunk)
                    .where(Chunk.file_id == file_id)
                    .order_by(Chunk.index)
                )
        return result.scalars().all()
    
    @handle_db_exceptions
    async def get_chunks_by_ids_in_collection(self, chunk_ids: list[UUID], collection_id):
        """
        按 chunk_id 列表查询 Chunk 内容，并强制归属到指定知识库（B2-B）。

        归属链：chunk.file_id -> file.uuid -> file.collection_id。
        跨知识库、file 关联无效或 collection_id 不符的 chunk 不会被返回，
        由调用方按「查询结果 ∩ 请求 chunk_ids」构建上下文。

        :param chunk_ids: 要查询的 Chunk ID 列表
        :param collection_id: 已授权知识库的 ID
        :return: 归属该知识库的 Chunk 对象列表
        """
        if not chunk_ids:
            return []

        stmt = (
            select(Chunk)
            .join(File, File.uuid == Chunk.file_id)
            .where(Chunk.uuid.in_(chunk_ids), File.collection_id == collection_id)
        )
        result = await self.db.execute(stmt)
        return result.scalars().all()

    @handle_db_exceptions
    async def get_collection_id_by_chunk_uuid(self, chunk_uuid: UUID):
        """
        查询 chunk 所属知识库（B2-B，引用接口用）。

        归属链：chunk.file_id -> file.uuid -> file.collection_id。
        chunk 不存在或 file 关联无效时返回 None，调用方统一按拒绝处理。

        :param chunk_uuid: Chunk UUID
        :return: 所属 collection_id，或 None
        """
        stmt = (
            select(File.collection_id)
            .join(Chunk, Chunk.file_id == File.uuid)
            .where(Chunk.uuid == chunk_uuid)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    @handle_db_exceptions
    async def get_collection_id_by_file_uuid(self, file_uuid: UUID):
        """
        查询 file 所属知识库（B3-B3，切分列表授权用）。

        file 不存在时返回 None，调用方统一按拒绝处理。
        参数绑定，不信任客户端提交的 collection_id。

        :param file_uuid: File UUID
        :return: 所属 collection_id，或 None
        """
        stmt = select(File.collection_id).where(File.uuid == file_uuid)
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()
    
    @handle_db_exceptions
    async def delete_chunks_by_file_id(self, file_id: UUID):
        query = delete(Chunk).where(Chunk.file_id == file_id)
        await self.db.execute(query)
        await self.db.commit()
 
    @handle_db_exceptions
    async def query_embedding_chunks(self):
        try:
            # 确保 db 已正确初始化
            if not self.db:
                print("错误: 数据库连接未初始化.")
                return []
            sql = self.sql_template_manager.render_sql("sql/chunk_query.sql.j2")
            # template = self.jinja_env.get_template('sql/chunk_query.sql.j2')
            # sql = template.render()
            result = await self.db.execute(text(sql))
            # 如果 result 为 None，说明 execute 失败
            if result is None:
                print("错误: SQL 执行返回 None.")
                return []

            columns = result.keys()
            rows = [dict(zip(columns, row)) for row in result.fetchall()]
            # await result.close()
            return rows
        except FileNotFoundError:
            print(f"错误: sql模板 'query.sql.j2' 不存在.")
        except Exception as e:
            print(f"错误执行sql: {e}")
        return []

    @handle_db_exceptions
    async def batch_update_status_by_uuids(self, uuids: list[UUID], new_status: int):
        """
        根据 UUID 列表批量更新 chunk 的 status 列。
        
        :param uuids: 要更新的 Chunk 的 UUID 列表
        :param new_status: 新的 status 值
        :return: 受影响的行数
        """
        query = (
            update(Chunk)
            .where(Chunk.uuid.in_(uuids))
            .values(status=new_status)
            .returning(Chunk.uuid)  # 返回受影响的 UUID 列表
        )
        result = await self.db.execute(query)
        await self.db.commit()
        return result.scalars().all()

    # @handle_db_exceptions
    # async def update_context(self, uuid: UUID, new_context: str) -> Chunk:
    #     query = (
    #         update(Chunk)
    #        .where(Chunk.uuid == uuid)
    #        .values(context=new_context)
    #        .returning(Chunk)
    #     )
    #     result = await self.db.execute(query)
    #     await self.db.commit()
    #     return result.scalar_one_or_none()
