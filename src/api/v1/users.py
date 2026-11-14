from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from src.core.api_contract import APIContract
from src.core.security import CurrentUser, require_admin
from src.db.pg_db import get_db
from src.schemas.user_dto import UserDTO
from src.services.user_service import UserService
from src.utils.logger import get_logger
logger = get_logger(__name__)

router = APIRouter(tags=["users"], prefix="/users")

# B3-B4：用户列表与详情收紧为 admin-only，堵住 member 枚举其他用户
# id/姓名/角色 的路径；member 自身信息统一走 /auth/me。
# UserDTO 白名单（id/name/role）不含 password_hash 等凭据字段。

@router.get("/{user_id}")
async def get_user(user_id: str, db: AsyncSession = Depends(get_db),
                   user: CurrentUser = Depends(require_admin)):
    user_service = UserService(db)
    return APIContract.success(await user_service.get_by_id(user_id))

@router.get("/")
async def list_users(db: AsyncSession = Depends(get_db),
                     user: CurrentUser = Depends(require_admin)):
    user_service = UserService(db)
    return APIContract.success(await user_service.get_all())