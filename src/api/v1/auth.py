from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.api_contract import APIContract
from src.core.security import CurrentUser, create_token, get_current_user
from src.db.pg_db import get_db
from src.schemas.auth_dto import ChangePasswordRequest, LoginRequest
from src.services.user_service import UserService
from src.utils.logger import get_logger

logger = get_logger(__name__)

router = APIRouter(tags=["auth"], prefix="/auth")

MAX_PASSWORD_BYTES = 72


@router.post("/login")
async def login(req: LoginRequest, db: AsyncSession = Depends(get_db)):
    user_service = UserService(db)
    user = await user_service.authenticate(req.username, req.password)
    if user is None:
        # 不区分「用户不存在」和「密码错」，避免枚举账号
        raise HTTPException(status_code=401, detail="用户名或密码不正确")

    token = create_token(user.id, user.name, user.role)
    return APIContract.success({
        "token": token,
        "user": {"id": user.id, "name": user.name, "role": user.role},
    })


@router.get("/me")
async def me(user: CurrentUser = Depends(get_current_user)):
    return APIContract.success({"id": user.id, "name": user.name, "role": user.role})


@router.post("/password")
async def change_password(
    req: ChangePasswordRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    if len(req.new_password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise HTTPException(status_code=400, detail=f"新密码不能超过 {MAX_PASSWORD_BYTES} 字节")

    user_service = UserService(db)
    ok = await user_service.change_password(user.id, req.old_password, req.new_password)
    if not ok:
        raise HTTPException(status_code=400, detail="原密码不正确")

    logger.info(f"用户 {user.id} 修改了密码")
    return APIContract.success("密码已修改")
