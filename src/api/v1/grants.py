"""管理员专用：知识库授权管理接口（B1）。

- POST   /grants/                          授予指定用户对指定知识库的 read 权限（幂等）
- DELETE /grants/?user_id=&collection_id=  撤销授权（重复撤销返回明确业务结果，不报 500）
- GET    /grants/collection/{collection_id} 某知识库的授权用户列表
- GET    /grants/user/{user_id}            某用户获得的知识库授权列表

权限：全部 require_db_admin（数据库角色核验，不只信 token role）。
B1 阶段 API 只允许授予 read；write/manage 是数据库预留值，本阶段不开放。
"""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.api_contract import APIContract
from src.core.security import CurrentUser, require_db_admin
from src.db.pg_db import get_db
from src.schemas.grant_dto import GrantRequest
from src.services.collection_auth import CollectionAuthService
from src.services.user_service import UserService
from src.utils.logger import get_logger

logger = get_logger(__name__)

router = APIRouter(tags=["grants"], prefix="/grants")

# B1 阶段 API 只允许授予 read
ALLOWED_PERMISSIONS = {"read"}


def _grant_to_dict(grant) -> dict:
    return {
        "user_id": grant.user_id,
        "collection_id": str(grant.collection_id),
        "permission": grant.permission,
        "created_at": grant.created_at.isoformat() if grant.created_at else None,
    }


@router.post("/")
async def grant_collection(
    req: GrantRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_db_admin),
):
    auth_service = CollectionAuthService(db)

    if req.permission not in ALLOWED_PERMISSIONS:
        raise HTTPException(status_code=400, detail="B1 阶段只允许授予 read 权限")

    target_user = await UserService(db).get_by_id(req.user_id)
    if target_user is None:
        raise HTTPException(status_code=400, detail="目标用户不存在")
    if target_user.role == "admin":
        raise HTTPException(status_code=400, detail="admin 全局拥有所有知识库权限，无需授权记录")

    collection = await auth_service.collection_dao.get_by_primary_key(req.collection_id)
    if collection is None:
        raise HTTPException(status_code=400, detail="目标知识库不存在")

    created = await auth_service.grant_read(req.user_id, req.collection_id)
    logger.info(f"授权: {req.user_id} -> {req.collection_id}, result={'created' if created else 'already_authorized'}")
    return APIContract.success({
        "user_id": req.user_id,
        "collection_id": str(req.collection_id),
        "permission": "read",
        "result": "created" if created else "already_authorized",
    })


@router.delete("/")
async def revoke_grant(
    user_id: str = Query(...),
    collection_id: UUID = Query(...),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_db_admin),
):
    auth_service = CollectionAuthService(db)
    revoked = await auth_service.revoke(user_id, collection_id)
    logger.info(f"撤销授权: {user_id} -> {collection_id}, revoked={revoked}")
    if not revoked:
        return APIContract.success({
            "user_id": user_id,
            "collection_id": str(collection_id),
            "revoked": False,
            "message": "未找到授权记录",
        })
    return APIContract.success({
        "user_id": user_id,
        "collection_id": str(collection_id),
        "revoked": True,
        "message": "授权已撤销",
    })


@router.get("/collection/{collection_id}")
async def list_collection_grants(
    collection_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_db_admin),
):
    auth_service = CollectionAuthService(db)
    grants = await auth_service.list_by_collection(collection_id)
    return APIContract.success([_grant_to_dict(g) for g in grants])


@router.get("/user/{user_id}")
async def list_user_grants(
    user_id: str,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_db_admin),
):
    auth_service = CollectionAuthService(db)
    grants = await auth_service.list_by_user(user_id)
    return APIContract.success([_grant_to_dict(g) for g in grants])
