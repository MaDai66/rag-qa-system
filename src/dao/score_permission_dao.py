"""成绩 RBAC 数据访问（迁移 0010 / 0011）。

约定：
- 本 DAO 的所有写方法都不 commit，事务边界由 Service 统一控制。
- 不使用 handle_db_exceptions 装饰器：它会在 SQLAlchemyError 时 rollback
  整个会话，破坏“账号创建一个事务 + username 重试 savepoint”的语义。
"""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class ScorePermissionDAO:
    def __init__(self, db: AsyncSession):
        self.db = db

    # ---------- 读取 ----------
    async def get_user_permissions(self, user_id: str) -> list[str]:
        rows = (await self.db.execute(text(
            "SELECT permission FROM score_user_permissions "
            "WHERE user_id = :uid ORDER BY permission"), {"uid": user_id})).scalars().all()
        return list(rows)

    async def get_bound_student_id(self, user_id: str) -> str | None:
        return (await self.db.execute(text(
            "SELECT student_id FROM score_student_bindings WHERE user_id = :uid"),
            {"uid": user_id})).scalar_one_or_none()

    async def get_binding_user_by_student(self, student_id: str) -> str | None:
        return (await self.db.execute(text(
            "SELECT user_id FROM score_student_bindings WHERE student_id = :sid"),
            {"sid": student_id})).scalar_one_or_none()

    async def get_user_row(self, user_id: str) -> dict | None:
        row = (await self.db.execute(text(
            'SELECT id, name, role, status, username, must_change_password '
            'FROM "user" WHERE id = :uid'), {"uid": user_id})).mappings().first()
        return dict(row) if row else None

    async def get_must_change_password(self, user_id: str) -> bool | None:
        return (await self.db.execute(text(
            'SELECT must_change_password FROM "user" WHERE id = :uid'),
            {"uid": user_id})).scalar_one_or_none()

    async def username_exists(self, username: str) -> bool:
        row = (await self.db.execute(text(
            'SELECT 1 FROM "user" WHERE username = :u'), {"u": username})).first()
        return row is not None

    async def get_legacy_score_access(self, user_id: str) -> bool:
        row = (await self.db.execute(text(
            "SELECT 1 FROM score_access WHERE user_id = :uid"), {"uid": user_id})).first()
        return row is not None

    # ---------- 账号创建（不 commit） ----------
    async def insert_user(self, user_id: str, name: str, username: str,
                          password_hash: str, must_change_password: bool = True) -> None:
        await self.db.execute(text(
            'INSERT INTO "user" '
            '(id, name, username, password_hash, role, status, must_change_password) '
            "VALUES (:id, :name, :username, :pwd, 'member', 1, :flag)"),
            {"id": user_id, "name": name, "username": username,
             "pwd": password_hash, "flag": must_change_password})

    async def insert_binding(self, user_id: str, student_id: str, created_by: str) -> None:
        await self.db.execute(text(
            "INSERT INTO score_student_bindings (user_id, student_id, created_by) "
            "VALUES (:uid, :sid, :by)"),
            {"uid": user_id, "sid": student_id, "by": created_by})

    # ---------- 权限写（不 commit） ----------
    async def insert_permission(self, user_id: str, permission: str, granted_by: str) -> bool:
        row = (await self.db.execute(text(
            "INSERT INTO score_user_permissions (user_id, permission, granted_by) "
            "VALUES (:uid, :perm, :by) "
            "ON CONFLICT (user_id, permission) DO NOTHING "
            "RETURNING id"),
            {"uid": user_id, "perm": permission, "by": granted_by})).first()
        return row is not None

    async def delete_permission(self, user_id: str, permission: str) -> bool:
        row = (await self.db.execute(text(
            "DELETE FROM score_user_permissions "
            "WHERE user_id = :uid AND permission = :perm RETURNING id"),
            {"uid": user_id, "perm": permission})).first()
        return row is not None

    async def add_permission_audit(self, target_user_id: str, permission: str,
                                   action: str, operator_id: str,
                                   reason: str | None = None) -> None:
        await self.db.execute(text(
            "INSERT INTO score_permission_audit "
            "(target_user_id, permission, action, operator_id, reason) "
            "VALUES (:tid, :perm, :act, :op, :reason)"),
            {"tid": target_user_id, "perm": permission, "act": action,
             "op": operator_id, "reason": reason})

    # ---------- 管理页查询 ----------
    async def list_permission_users(self, query: str | None,
                                    limit: int, offset: int) -> list[dict]:
        where, params = self._user_filter(query)
        params.update({"limit": limit, "offset": offset})
        rows = (await self.db.execute(text(
            'SELECT u.id, u.name, u.role, u.status, u.username, '
            '       b.student_id AS bound_student_id, '
            '       ARRAY(SELECT p.permission FROM score_user_permissions p '
            '             WHERE p.user_id = u.id ORDER BY p.permission) AS permissions, '
            '       EXISTS(SELECT 1 FROM score_access a WHERE a.user_id = u.id) '
            '             AS legacy_score_access '
            'FROM "user" u '
            "LEFT JOIN score_student_bindings b ON b.user_id = u.id "
            f"{where} "
            "ORDER BY u.create_time DESC, u.id "
            "LIMIT :limit OFFSET :offset"), params)).mappings().all()
        return [dict(r) for r in rows]

    async def count_permission_users(self, query: str | None) -> int:
        where, params = self._user_filter(query)
        return int((await self.db.execute(text(
            'SELECT count(*) FROM "user" u '
            "LEFT JOIN score_student_bindings b ON b.user_id = u.id "
            f"{where}"), params)).scalar_one())

    @staticmethod
    def _user_filter(query: str | None) -> tuple[str, dict]:
        if not query:
            return "", {}
        return (
            "WHERE (u.name ILIKE :like OR u.username ILIKE :like "
            "       OR u.id ILIKE :like OR b.student_id ILIKE :like)",
            {"like": f"%{query}%"},
        )

    async def list_permission_audit(self, user_id: str | None,
                                    limit: int, offset: int) -> list[dict]:
        where, params = ("WHERE target_user_id = :uid", {"uid": user_id}) \
            if user_id else ("", {})
        params.update({"limit": limit, "offset": offset})
        rows = (await self.db.execute(text(
            "SELECT id, target_user_id, permission, action, operator_id, reason, created_at "
            "FROM score_permission_audit "
            f"{where} "
            "ORDER BY created_at DESC, id DESC "
            "LIMIT :limit OFFSET :offset"), params)).mappings().all()
        return [dict(r) for r in rows]

    async def count_permission_audit(self, user_id: str | None) -> int:
        where, params = ("WHERE target_user_id = :uid", {"uid": user_id}) \
            if user_id else ("", {})
        return int((await self.db.execute(text(
            f"SELECT count(*) FROM score_permission_audit {where}"), params)).scalar_one())
