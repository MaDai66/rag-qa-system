from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.api_contract import APIContract
from src.core.security import CurrentUser, create_token, get_current_user
from src.dao.score_permission_dao import ScorePermissionDAO
from src.db.pg_db import get_db
from src.schemas.auth_dto import ChangePasswordRequest, ChangeUsernameRequest, LoginRequest
from src.services.user_service import InvalidUsername, UserService, UsernameConflict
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
    dao = ScorePermissionDAO(db)
    return APIContract.success({
        "token": token,
        "user": {"id": user.id, "name": user.name, "role": user.role},
        "must_change_password": bool(await dao.get_must_change_password(user.id)),
        "bound_student_id": await dao.get_bound_student_id(user.id),
        # 只返回当前用户自己的权限码，供前端区分成绩中心/映射管理入口；
        # 所有成绩数据接口仍由后端依赖逐次查库校验。
        "score_permissions": await dao.get_user_permissions(user.id),
    })


@router.get("/me")
async def me(user: CurrentUser = Depends(get_current_user),
             db: AsyncSession = Depends(get_db)):
    dao = ScorePermissionDAO(db)
    return APIContract.success({
        "id": user.id,
        "name": user.name,
        "role": user.role,
        "must_change_password": user.must_change_password,
        "bound_student_id": await dao.get_bound_student_id(user.id),
        "score_permissions": await dao.get_user_permissions(user.id),
    })


@router.post("/password")
async def change_password(
    req: ChangePasswordRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    # 校验必须在调用 UserService 之前完成：失败时不能哈希、不能清除
    # must_change_password，否则首次登录强制改密会被空密码/原密码绕过。
    if not req.new_password:
        raise HTTPException(status_code=400, detail="新密码不能为空")
    if len(req.new_password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise HTTPException(status_code=400, detail=f"新密码不能超过 {MAX_PASSWORD_BYTES} 字节")
    if req.new_password == req.old_password:
        raise HTTPException(status_code=400, detail="新密码不能与当前密码相同")

    user_service = UserService(db)
    ok = await user_service.change_password(user.id, req.old_password, req.new_password)
    if not ok:
        raise HTTPException(status_code=400, detail="原密码不正确")

    logger.info(f"用户 {user.id} 修改了密码")
    return APIContract.success("密码已修改")


@router.patch("/username")
async def change_username(
    req: ChangeUsernameRequest,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
):
    try:
        ok = await UserService(db).change_username(user.id, req.username)
    except InvalidUsername as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except UsernameConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if not ok:
        raise HTTPException(status_code=404, detail="用户不存在")

    # 不在日志里写用户名本身
    logger.info(f"用户 {user.id} 修改了用户名")
    return APIContract.success({"username": req.username.strip()})
