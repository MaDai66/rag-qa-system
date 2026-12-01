from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from src.core.api_contract import APIContract
from src.core.security import CurrentUser, require_admin, require_db_admin
from src.db.pg_db import get_db
from src.schemas.student_account_dto import CreateStudentAccountRequest
from src.schemas.user_dto import UserDTO
from src.services.student_account_service import (
    StudentAccountError,
    StudentAccountService,
)
from src.services.user_service import UserService
from src.utils.logger import get_logger
logger = get_logger(__name__)

router = APIRouter(tags=["users"], prefix="/users")


@router.post("/students")
async def create_student_account(req: CreateStudentAccountRequest,
                                 db: AsyncSession = Depends(get_db),
                                 user: CurrentUser = Depends(require_db_admin)):
    """管理员按学号创建学生账号：user + 绑定 + 三项默认权限 + 审计，单事务。

    初始密码只在本次响应返回一次，不写日志。
    """
    try:
        data = await StudentAccountService(db).create_account(req.student_id, user.id)
    except StudentAccountError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    return APIContract.success(data)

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