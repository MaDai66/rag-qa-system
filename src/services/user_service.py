from sqlalchemy.ext.asyncio import AsyncSession
from src.core.security import hash_password, verify_password
from src.dao.user_dao import UserDAO
from src.schemas.user_dto import UserDTO
from src.services.base_service import BaseService


class UserService(BaseService):
    def __init__(self, db: AsyncSession):
        super().__init__(UserDAO(db), UserDTO)

    async def authenticate(self, username: str, password: str):
        """用户名 + 密码 + 启用状态验证。成功返回 UserDTO，失败返回 None（不区分原因，防枚举）。

        B2-A：status != 1（停用）的用户拒绝登录，不签发新 token。
        """
        user = await self.dao.get_by_username(username)
        if not user or not user.password_hash:
            return None
        if not verify_password(password, user.password_hash):
            return None
        if user.status != 1:
            return None
        return UserDTO(id=user.id, name=user.name or "", role=user.role or "member")

    async def change_password(self, user_id: str, old_password: str, new_password: str) -> bool:
        """校验原密码后改密。原密码不对或用户不存在返回 False。"""
        user = await self.dao.get_by_primary_key(user_id)
        if not user or not user.password_hash:
            return False
        if not verify_password(old_password, user.password_hash):
            return False
        await self.dao.update_by_primary_key(user_id, password_hash=hash_password(new_password))
        return True
