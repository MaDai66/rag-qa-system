from src.dao.collection_dao import CollectionDAO
from sqlalchemy.ext.asyncio import AsyncSession
from src.schemas.collection_dto import CollectionDTO
from src.services.base_service import BaseService
from src.utils.logger import get_logger
from src.utils.upload_store import remove_upload

logger = get_logger(__name__)


class CollectionService(BaseService):
    def __init__(self, db: AsyncSession):
        super().__init__(CollectionDAO(db), CollectionDTO)
        self.dao: CollectionDAO = self.dao

    async def delete(self, uuid) -> bool:
        """删集合，同时清掉它下面的文件、切片、向量和磁盘文件。"""
        files = await self.dao.delete_cascade(uuid)
        for file_id, file_name in files:
            remove_upload(file_id, file_name)
        logger.info(f"集合 {uuid} 已删除，连带 {len(files)} 个文件")
        return True
