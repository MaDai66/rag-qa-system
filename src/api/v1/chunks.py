import uuid as uuid_lib
from typing import List
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from src.core.api_contract import APIContract
from src.core.security import CurrentUser, get_current_user, require_admin
from src.db.pg_db import get_db
from src.schemas.chunk_dto import ChunkDTO
from src.schemas.data_dict_dto import DataDictionaryDTO
from src.services.chunk_service import ChunkService
from src.services.collection_auth import CollectionAuthService
from src.services.data_dictionary_service import DataDictionaryService

router = APIRouter(tags=["chunks"], prefix="/chunks")


@router.post("/")
async def create_chunk(chunk: ChunkDTO, db: AsyncSession = Depends(get_db),
                       user: CurrentUser = Depends(require_admin)):
    chunk_service = ChunkService(db)
    return APIContract.success(await chunk_service.create_chunk(chunk))

@router.put("/{uuid}")
async def update_chunk(uuid: str, content: str, db: AsyncSession = Depends(get_db),
                       user: CurrentUser = Depends(require_admin)):
    chunk_service = ChunkService(db)
    return APIContract.success(await chunk_service.update_chunk_context(uuid, content))

@router.get("/chunk/{uuid}")
async def get_chunk_by_chunk_id(uuid: str, db: AsyncSession = Depends(get_db),
                                user: CurrentUser = Depends(get_current_user)):
    # B2-B：引用弹窗对 member 开放，但必须先做 chunk -> file -> collection 归属授权，
    # 防止伪造 chunk UUID 越权读取其他知识库正文。
    # chunk 不存在 / 归属无效 / 未授权 / UUID 格式非法 统一 403 同文案，防资源枚举；
    # 授权判断全部完成之后才取正文，绝不先返回内容再判断。
    try:
        uuid_lib.UUID(uuid)
    except ValueError:
        raise HTTPException(status_code=403, detail="无权访问该知识库")
    chunk_service = ChunkService(db)
    collection_id = await chunk_service.get_collection_id_by_chunk_uuid(uuid)
    if collection_id is None:
        raise HTTPException(status_code=403, detail="无权访问该知识库")
    access = await CollectionAuthService(db).can_access(user.id, collection_id)
    if not access.allowed:
        raise HTTPException(status_code=403, detail="无权访问该知识库")
    # ChunkService 没有 get_chunk 这个方法，原来这行一定是 500。
    # 改用基类的 get_by_id，它走主键查，而 ChunkDAO 的主键就是 uuid，等价。
    return APIContract.success(await chunk_service.get_by_id(uuid))

@router.get("/file/{file_id}")
async def get_chunks_by_file_id(file_id: str, db: AsyncSession = Depends(get_db),
                                user: CurrentUser = Depends(get_current_user)):
    # B3-B3：member 可查授权知识库文件的切分列表。顺序：
    # 身份 -> UUID 格式校验 -> file 真实归属 collection（查库，不信客户端）
    # -> can_access -> 全部通过后才查 chunk 列表，绝不提前读正文。
    # 非法格式 / file 不存在 / 未授权统一 403 同文案（防枚举）；
    # admin 直通，保持原有行为（不存在的 file 返回空列表）。
    chunk_service = ChunkService(db)
    if user.role != "admin":
        try:
            uuid_lib.UUID(file_id)
        except ValueError:
            raise HTTPException(status_code=403, detail="无权访问该知识库")
        collection_id = await chunk_service.get_collection_id_by_file_uuid(file_id)
        if collection_id is None:
            raise HTTPException(status_code=403, detail="无权访问该知识库")
        access = await CollectionAuthService(db).can_access(user.id, collection_id)
        if not access.allowed:
            raise HTTPException(status_code=403, detail="无权访问该知识库")
    return APIContract.success(await chunk_service.get_chunks_by_file_id(file_id))

@router.delete("/{uuid}")
async def delete_chunk(uuid: str, db: AsyncSession = Depends(get_db),
                       user: CurrentUser = Depends(require_admin)):
    chunk_service = ChunkService(db)
    return APIContract.success(await chunk_service.delete_chunk(uuid))
