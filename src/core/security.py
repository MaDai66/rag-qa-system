"""密码哈希与 JWT 的纯函数 + FastAPI 依赖。

- hash_password / verify_password：bcrypt，72 字节上限由调用方先判（bcrypt 5.x 超长直接抛 ValueError）。
- create_token / decode_token：HS256，有效期 7 天，payload 固定 sub/name/role/exp。
- get_current_user（B2-A）：解码 JWT 后以 sub 查库，身份以数据库为准——
  用户不存在或已停用（status != 1）一律 401，返回的 name/role 取自数据库。
- require_admin：在 get_current_user 之上加角色判断（role 为数据库角色）。
- require_db_admin：授权管理接口用，额外查库复核（B1 引入）。
"""
import time

import bcrypt
import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.auth_config import get_secret
from src.db.pg_db import get_db
from src.models.user import User

TOKEN_TTL_SECONDS = 7 * 24 * 3600
_ALGORITHM = "HS256"

# 首次登录强制改密期间，唯一放行的三个接口（login 本身不经过 get_current_user）
PASSWORD_CHANGE_ALLOWLIST = frozenset({
    "/api/v1/auth/me",
    "/api/v1/auth/password",
    "/api/v1/auth/username",
})


class CurrentUser(BaseModel):
    id: str
    name: str
    role: str
    must_change_password: bool = False


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except (ValueError, TypeError):
        # 库里的哈希格式坏掉或密码超长：当校验失败处理，不抛 500
        return False


def create_token(user_id: str, name: str, role: str) -> str:
    payload = {
        "sub": user_id,
        "name": name,
        "role": role,
        "exp": int(time.time()) + TOKEN_TTL_SECONDS,
    }
    return jwt.encode(payload, get_secret(), algorithm=_ALGORITHM)


def decode_token(token: str) -> dict:
    return jwt.decode(token, get_secret(), algorithms=[_ALGORITHM])


_bearer = HTTPBearer(auto_error=False)


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
) -> CurrentUser:
    if credentials is None:
        raise HTTPException(status_code=401, detail="需要登录")
    try:
        payload = decode_token(credentials.credentials)
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="登录状态无效")
    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="登录状态无效")

    # B2-A：身份以数据库为准。token 里的 name/role 不作为身份依据；
    # 用户不存在或已停用（status != 1）一律 401。
    result = await db.execute(select(User).where(User.id == user_id))
    db_user = result.scalar_one_or_none()
    if db_user is None or db_user.status != 1:
        raise HTTPException(status_code=401, detail="登录状态无效")

    # 首次登录强制改密：除 me/password/username 外一律拦截（后端统一执行，前端无法绕过）
    if db_user.must_change_password and request.url.path not in PASSWORD_CHANGE_ALLOWLIST:
        raise HTTPException(status_code=403, detail="首次登录需先修改初始密码")

    return CurrentUser(
        id=db_user.id,
        name=db_user.name or "",
        role=db_user.role or "member",
        must_change_password=bool(db_user.must_change_password),
    )


async def require_admin(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    # B2-A：get_current_user 已按数据库回填身份，此处 role 是数据库角色，不再依赖 token。
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="没有权限")
    return user


async def require_db_admin(
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> CurrentUser:
    """授权管理接口的管理员复核：查库验 role + status。

    B2-A 起 get_current_user 已查库回填身份（不存在/停用 → 401），
    本依赖再做一次数据库复核（冗余但无害的纵深防御），
    确保权限发放入口绝不信 token 里的 role。
    """
    result = await db.execute(select(User).where(User.id == user.id))
    db_user = result.scalar_one_or_none()
    if (
        db_user is None
        or db_user.role != "admin"
        or db_user.status != 1
    ):
        raise HTTPException(status_code=403, detail="没有权限")
    return user


async def require_score_access(
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> CurrentUser:
    """[DEPRECATED] 旧成绩授权：仅保留兼容，不再被任何成绩查询路由使用。

    新代码请使用 src.core.score_permission_deps 中的 RBAC 依赖。
    成绩查询授权（独立于知识库 collection 授权）。

    - admin 直接放行
    - member 必须存在 score_access 行，每次请求查库 → 撤权即时生效
    - 不复用 JWT 中的角色或授权缓存；不读 user_collection

    延迟导入 ScoreDAO，避免 security 与 dao 层产生模块级循环依赖。
    """
    if user.role == "admin":
        return user
    from src.dao.score_dao import ScoreDAO
    if not await ScoreDAO(db).has_score_access(user.id):
        raise HTTPException(status_code=403, detail="无权查询成绩数据")
    return user
