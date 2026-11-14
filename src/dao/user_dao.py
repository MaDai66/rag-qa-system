from sqlalchemy import select
from src.core.exception_handler import handle_db_exceptions
from src.dao.base_dao import BaseDAO
from src.models.user import User

class UserDAO(BaseDAO):
    def __init__(self, db):
        super().__init__(db, User)

    @handle_db_exceptions
    async def get_by_username(self, username: str):
        result = await self.db.execute(select(User).where(User.username == username))
        return result.scalar_one_or_none()
