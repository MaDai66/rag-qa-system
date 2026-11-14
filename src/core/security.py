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
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.auth_config import get_secret
from src.db.pg_db import get_db
from src.models.user import User

TOKEN_TTL_SECONDS = 7 * 24 * 3600
_ALGORITHM = "HS256"


class CurrentUser(BaseModel):
    id: str
    name: str
    role: str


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

    return CurrentUser(
        id=db_user.id,
        name=db_user.name or "",
        role=db_user.role or "member",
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
