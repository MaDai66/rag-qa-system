"""学生账号创建：user + 绑定 + 默认权限 + 初始化审计，单事务提交。

- 管理员只输入学号；姓名取自 score_students。
- username / 初始密码由服务端随机生成；初始密码只返回一次，不写日志、不落库明文。
- DAO 不 commit；本服务统一 commit / rollback。
"""
import secrets
import uuid

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.security import hash_password
from src.dao.score_dao import ScoreDAO
from src.dao.score_permission_dao import ScorePermissionDAO
from src.services.score_permission_service import DEFAULT_STUDENT_PERMISSIONS
from src.utils.logger import get_logger

logger = get_logger(__name__)

USERNAME_MAX_LEN = 64
USERNAME_RETRY = 5
BCRYPT_MAX_BYTES = 72
BINDING_UNIQUE_CONSTRAINTS = frozenset({
    "uk_score_binding_student",
    "uk_score_binding_user",
})


def _is_binding_unique_conflict(exc: IntegrityError) -> bool:
    """判断是否为绑定表的唯一约束冲突。

    优先读取驱动暴露的约束名（asyncpg 的 UniqueViolationError.constraint_name）；
    字段不存在或为空时，退回异常文本匹配。字段存在但不是绑定约束时，不做文本兜底，
    避免把其他完整性错误误判为“学号已绑定”。
    """
    orig = getattr(exc, "orig", None)
    constraint = getattr(orig, "constraint_name", None)
    if constraint:
        return constraint in BINDING_UNIQUE_CONSTRAINTS
    message = str(orig or exc)
    return any(name in message for name in BINDING_UNIQUE_CONSTRAINTS)


class StudentAccountError(Exception):
    """学生账号创建业务异常基类。"""
    status_code = 400


class InvalidStudentId(StudentAccountError):
    status_code = 400


class StudentNotFound(StudentAccountError):
    status_code = 404


class StudentAlreadyBound(StudentAccountError):
    status_code = 409


class UsernameUnavailable(StudentAccountError):
    status_code = 409


class StudentAccountService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.dao = ScorePermissionDAO(db)

    async def create_account(self, student_id: str, operator_id: str) -> dict:
        sid = (student_id or "").strip()
        if not sid or len(sid) > 32:
            raise InvalidStudentId("student_id 不能为空且长度不能超过 32")

        student = await ScoreDAO(self.db).get_student(sid)
        if student is None:
            raise StudentNotFound("学号不存在")
        if await self.dao.get_binding_user_by_student(sid) is not None:
            raise StudentAlreadyBound("该学号已绑定账号")

        student_name = student["student_name"]
        user_id = str(uuid.uuid4())

        initial_password = secrets.token_urlsafe(9)
        if len(initial_password.encode("utf-8")) > BCRYPT_MAX_BYTES:
            # token_urlsafe(9) 固定 12 字符，此分支仅作防御
            raise StudentAccountError("初始密码超出 bcrypt 限制")
        password_hash = hash_password(initial_password)

        try:
            username = await self._insert_user_with_retry(user_id, student_name, password_hash)
            await self.dao.insert_binding(user_id, sid, operator_id)
            for permission in DEFAULT_STUDENT_PERMISSIONS:
                await self.dao.insert_permission(user_id, permission, operator_id)
                await self.dao.add_permission_audit(
                    user_id, permission, "grant", operator_id, "account_init")
            await self.db.commit()
        except IntegrityError as exc:
            await self.db.rollback()
            # 只有确认是绑定表唯一约束冲突才转 409；其他完整性错误保持原有语义
            if _is_binding_unique_conflict(exc):
                raise StudentAlreadyBound("该学号已绑定账号") from exc
            raise StudentAccountError("账号创建失败，请重试") from exc
        except Exception:
            await self.db.rollback()
            raise

        return {
            "user": {
                "id": user_id,
                "name": student_name,
                "role": "member",
                "username": username,
            },
            "bound_student_id": sid,
            "initial_password": initial_password,
            "must_change_password": True,
        }

    async def _insert_user_with_retry(self, user_id: str, name: str,
                                      password_hash: str) -> str:
        """随机 username，唯一冲突时用 savepoint 回滚本次尝试后重试。"""
        for _ in range(USERNAME_RETRY):
            candidate = f"stu_{secrets.token_hex(4)}"
            if len(candidate) > USERNAME_MAX_LEN:
                continue
            if await self.dao.username_exists(candidate):
                continue
            try:
                async with self.db.begin_nested():
                    await self.dao.insert_user(
                        user_id, name, candidate, password_hash,
                        must_change_password=True)
                return candidate
            except IntegrityError:
                continue
        raise UsernameUnavailable("用户名生成失败，请重试")
