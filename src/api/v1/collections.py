from datetime import datetime, timezone
from typing import List
import uuid
from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession
from src.core.api_contract import APIContract
from src.core.security import CurrentUser, get_current_user, require_admin
from src.db.pg_db import get_db
from src.schemas.collection_brief_dto import CollectionBriefDTO
from src.services.collection_auth import CollectionAuthService
from src.services.collection_service import CollectionService

router = APIRouter(tags=["collections"], prefix="/collections")


@router.post("/")
async def create(data: dict, db: AsyncSession = Depends(get_db),
                 user: CurrentUser = Depends(require_admin)):
    print(f"新建collection name:{data}")
    service = CollectionService(db)
    return APIContract.success(await service.create(name=data.get("name"),uuid=uuid.uuid1(),create_time=datetime.now(timezone.utc)))

@router.put("/{uuid}")
async def update(uuid: str, data: dict, db: AsyncSession = Depends(get_db),
                 user: CurrentUser = Depends(require_admin)):
    service = CollectionService(db)
    return APIContract.success(await service.update(uuid, name=data.get("name")))

@router.get("/my")
async def get_my_collections(db: AsyncSession = Depends(get_db),
                             user: CurrentUser = Depends(get_current_user)):
    # B3-B1：当前用户可访问的知识库列表。admin 返回全部，member 只返回 read 授权库。
    # 注册顺序必须在 /{uuid} 之前，否则 "my" 会被动态路由捕获。
    # 返回裁剪 DTO（uuid/name/create_time），不含 cmetadata 等内部元数据。
    auth_service = CollectionAuthService(db)
    collections = await auth_service.list_accessible(user.id)
    return APIContract.success(
        [CollectionBriefDTO.model_validate(c).model_dump(mode="json") for c in collections]
    )

@router.get("/{uuid}")
async def get_by_id(uuid: str, db: AsyncSession = Depends(get_db),
                    user: CurrentUser = Depends(require_admin)):
    service = CollectionService(db)
    return APIContract.success(await service.get_by_id(uuid))

@router.get("/")
async def get_all(db: AsyncSession = Depends(get_db),
                  user: CurrentUser = Depends(require_admin)):
    service = CollectionService(db)
    return APIContract.success(await service.get_all())

@router.delete("/{uuid}")
async def delete(uuid: str, db: AsyncSession = Depends(get_db),
                 user: CurrentUser = Depends(require_admin)):
    service = CollectionService(db)
    return APIContract.success(await service.delete(uuid))
