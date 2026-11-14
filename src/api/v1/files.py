from datetime import datetime, timezone
import os
import uuid
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from src.core.api_contract import APIContract
from src.core.security import CurrentUser, get_current_user, require_admin
from src.db.pg_db import get_db
from src.handler.vector.partition_handler import PartitionHandler, SUPPORTED_EXTENSIONS
from src.schemas.file_brief_dto import FileBriefDTO
from src.services.chunk_service import ChunkService
from src.services.collection_auth import CollectionAuthService
from src.services.embedding_service import EmbeddingService
from src.services.file_service import FileService
from src.utils.logger import get_logger
from src.utils.upload_store import build_save_path, remove_upload
logger = get_logger(__name__)

router = APIRouter(tags=["files"], prefix="/files")


@router.post("/")
async def upload_files(file: UploadFile = File(...), collection_id: str = Form(None),
                       db: AsyncSession = Depends(get_db), user: CurrentUser = Depends(require_admin)):
    # 白名单只有 partition_handler 那一份，这里不再另写一个，避免两处漂移
    logger.info(f"upload file file.filename={file.filename},collection_id={collection_id}")
    file_extension = os.path.splitext(file.filename)[1].lower()
    if file_extension not in SUPPORTED_EXTENSIONS:
        allowed = "、".join(sorted(SUPPORTED_EXTENSIONS))
        return JSONResponse(status_code=400, content=APIContract.error(
            400,
            f"不支持的文件类型 {file_extension or '（无扩展名）'}，只收 {allowed}。"
            f".doc / .xls 这类老格式请先另存为新格式。"))

    # 落盘名带 uuid：同名文件传两次不互相覆盖，回滚时也只删自己这一份
    file_uuid = uuid.uuid1()
    save_path = build_save_path(file_uuid, file.filename)
    try:
        with open(save_path, "wb") as f:
            f.write(await file.read())
        logger.info(f"File {file.filename} uploaded successfully.")
    except Exception as e:
        logger.error(f"Failed to save file {file.filename}: {e}")
        return JSONResponse(status_code=400,
                            content=APIContract.error(400, f"Failed to save file {file.filename}: {e}"))

    file_service = FileService(db)
    file_dto = await file_service.create(file_name=file.filename,
                        uuid=file_uuid,
                        collection_id = collection_id,
                        file_extension = file_extension[1::],
                        create_time=datetime.now(timezone.utc)
                )
    logger.info(f"File {file.filename} create file table successfully 信息:{file_dto}")

    part_handler = PartitionHandler()
    try:
        quality = await part_handler.file_partition(file_id=file_dto.uuid, file_name=file.filename, file_path=save_path, file_extension=file_extension)
    except Exception as e:
        # 解析或入库失败：批次插入可能已经写进去一半，按 file_id 把三张表清干净，
        # 再删磁盘文件。任何一步回滚失败都只记日志，不盖住真正的错误。
        logger.exception(f"文件 {file.filename} 解析失败，开始回滚 file_id={file_uuid}")
        for name, step in (
            ("embedding", lambda: EmbeddingService(db).delete_embedding_by_file_id(str(file_uuid))),
            ("chunk", lambda: ChunkService(db).delete_chunks_by_file_id(str(file_uuid))),
            ("file", lambda: FileService(db).delete_file(str(file_uuid))),
        ):
            try:
                await step()
            except Exception as rollback_err:
                logger.error(f"回滚 {name} 表失败: {rollback_err}")
        remove_upload(file_uuid, file.filename)
        return JSONResponse(status_code=400,
                            content=APIContract.error(400, f"解析失败，已回滚：{e}"))

    return APIContract.success({"filename": file.filename, "chunks": quality["chunks"],
                                "quality": quality,
                                "message": "File store to chunk successfully."})

@router.get("/")
async def get_all(collection_id: str = Query(None), db: AsyncSession = Depends(get_db),
                  user: CurrentUser = Depends(get_current_user)):
    # B3-B2：admin 行为不变（可不传 collection_id 查全量、按库查询同原行为）；
    # member 必须传 collection_id，先 can_access 授权（未授权统一 403 同文案），
    # 通过后才执行参数化 SQL——每一行的 file.collection_id 都由数据库真实归属过滤，
    # 不信任客户端提交的 collection_id 判断归属。
    # member 返回裁剪 DTO（无 cmetadata/路径），admin 保持原 FileDTO 结构。
    if collection_id:
        try:
            uuid.UUID(collection_id)
        except ValueError:
            return APIContract.error(400, f"collection_id 不是合法 UUID: {collection_id}")
    if user.role != "admin":
        if not collection_id:
            raise HTTPException(status_code=400, detail="member 查询文件必须指定 collection_id")
        access = await CollectionAuthService(db).can_access(user.id, collection_id)
        if not access.allowed:
            raise HTTPException(status_code=403, detail="无权访问该知识库")
    service = FileService(db)
    results = await service.query_files(collection_id)
    if results and user.role != "admin":
        return APIContract.success(
            [FileBriefDTO.model_validate(r.model_dump()).model_dump(mode="json") for r in results]
        )
    return APIContract.success(results)

@router.delete("/")
async def delete_file(file_id: str = Query(...), db: AsyncSession = Depends(get_db),
                      user: CurrentUser = Depends(require_admin)):
    service = FileService(db)
    # 先取文件名，删完行就查不到了；磁盘文件靠它兜底定位
    file_dto = await service.get_by_id(file_id)
    if not file_dto:
        return APIContract.error(404, f"文件不存在：{file_id}")

    await EmbeddingService(db).delete_embedding_by_file_id(file_id)
    await ChunkService(db).delete_chunks_by_file_id(file_id)
    await service.delete_file(file_id)
    # 以前只删库不删盘，uploads 目录只增不减
    remove_upload(file_id, file_dto.file_name)

    return APIContract.success(True)