import logging
from uuid import UUID
from singleton_decorator import singleton
from src.dao.chunk_dao import ChunkDAO
from src.schemas.chunk_dto import ChunkDTO
from sqlalchemy.ext.asyncio import AsyncSession
from src.schemas.chunk_embedding_dto import ChunkEmbeddingDTO
from src.services.base_service import BaseService
from src.utils.logger import get_logger
logger = get_logger(__name__)

class ChunkService(BaseService):
    def __init__(self, db: AsyncSession):
        super().__init__(ChunkDAO(db), ChunkDTO)
        self.dao: ChunkDAO = self.dao
        

    async def get_chunks_by_file_id(self, file_id: UUID) -> list[ChunkDTO]:
        chunks = await self.dao.get_by_file_id(file_id)
        return [
            ChunkDTO(
                uuid=chunk.uuid,
                file_id=chunk.file_id,
                file_name=chunk.file_name,
                context=chunk.context,
                index=chunk.index,
                status=chunk.status,
                create_time=chunk.create_time
            ) for chunk in chunks
        ]
    
    async def get_chunks_by_ids_in_collection(self, chunk_ids: list[UUID], collection_id):
        """按 chunk_id 列表取正文，并强制 chunk -> file -> collection 归属到指定知识库（B2-B）。"""
        chunks = await self.dao.get_chunks_by_ids_in_collection(chunk_ids, collection_id)
        return [
            ChunkDTO(
                uuid=chunk.uuid,
                file_id=chunk.file_id,
                file_name=chunk.file_name,
                context=chunk.context,
                index=chunk.index,
                status=chunk.status,
                create_time=chunk.create_time
            ) for chunk in chunks
        ]

    async def get_collection_id_by_chunk_uuid(self, chunk_uuid: UUID):
        """查询 chunk 所属知识库（B2-B，引用接口授权用）。chunk 不存在或归属无效返回 None。"""
        return await self.dao.get_collection_id_by_chunk_uuid(chunk_uuid)

    async def get_collection_id_by_file_uuid(self, file_uuid: UUID):
        """查询 file 所属知识库（B3-B3，切分列表授权用）。file 不存在返回 None。"""
        return await self.dao.get_collection_id_by_file_uuid(file_uuid)

    async def query_embedding_chunks(self):
        results = await self.dao.query_embedding_chunks()
        if results:
            return [ChunkEmbeddingDTO.model_validate(result) for result in results]
        return None
    
    async def batch_update_status_by_uuids(self, uuids: list[UUID], new_status: int):
        results = await self.dao.batch_update_status_by_uuids(uuids, new_status)
        logger.info(f"Updated {len(results)} chunks to status {new_status}")
    
    async def delete_chunks_by_file_id(self, file_id: UUID):
        await self.dao.delete_chunks_by_file_id(file_id)
        logger.info(f"Deleted chunks by file_id {file_id}")