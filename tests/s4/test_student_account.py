# -*- coding: utf-8 -*-
"""S5 学生账号创建、创建失败回滚、首次改密强制流程。

只使用 langchat_test；API 请求通过 redirect_app_db 指向测试库。
临时用户/绑定/权限/审计在 finally 中清理，并断言恢复测试前计数。
"""
import asyncio
import secrets
import sys
import uuid
from pathlib import Path
from unittest.mock import patch

LANGCHAT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(LANGCHAT))

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.db_config import test_db_url
from tests.db_isolation import redirect_app_db

results = []


def check(name, cond, extra=""):
    results.append(bool(cond))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}{(' ' + extra) if extra else ''}")


async def main():
    import httpx
    import src.core.auth_config as auth_config
    from src.core.security import create_token, verify_password
    from src.dao.score_permission_dao import ScorePermissionDAO
    from src.services.student_account_service import StudentAccountService
    from src.main import app

    url = test_db_url()
    engine = create_async_engine(url)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    results.clear()
    admin_id = str(uuid.uuid4())
    student_sid, fail_sid = (f"s5_{uuid.uuid4().hex[:24]}" for _ in range(2))
    student_name = "合成账号测试学生"
    previous_secret = auth_config._secret
    fixtures_ready = False
    created_uid = None
    created_username = None
    initial_password = None
    baseline = {}

    async def snapshot(db):
        return {
            "user": (await db.execute(text('SELECT count(*) FROM "user"'))).scalar_one(),
            "students": (await db.execute(text("SELECT count(*) FROM score_students"))).scalar_one(),
            "bindings": (await db.execute(text("SELECT count(*) FROM score_student_bindings"))).scalar_one(),
            "permissions": (await db.execute(text("SELECT count(*) FROM score_user_permissions"))).scalar_one(),
            "audit": (await db.execute(text("SELECT count(*) FROM score_permission_audit"))).scalar_one(),
        }

    try:
        async with maker.begin() as db:
            baseline = await snapshot(db)
            await db.execute(text(
                'INSERT INTO "user" (id, name, role) VALUES (:id, :name, :role)'
            ), {"id": admin_id, "name": "合成测试管理员", "role": "admin"})
            await db.execute(text(
                "INSERT INTO score_students (student_id, student_name) VALUES "
                "(:student, :name), (:failure, :failure_name)"
            ), {"student": student_sid, "name": student_name,
                "failure": fail_sid, "failure_name": "合成回滚测试学生"})
        fixtures_ready = True
        auth_config._secret = secrets.token_bytes(32)

        admin_h = {"Authorization": f"Bearer {create_token(admin_id, 's5', 'admin')}"}
        new_username = f"s5_{uuid.uuid4().hex[:12]}"
        new_password = f"S5-{uuid.uuid4().hex}"
        token_a = None
        token_b = None

        async with redirect_app_db(app, maker, url):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport,
                                          base_url="http://testserver") as c:
                # ---------- A. 创建 ----------
                r = await c.post("/api/v1/users/students", headers=admin_h,
                                 json={"student_id": student_sid})
                data = r.json().get("data") or {}
                user = data.get("user") or {}
                created_uid = user.get("id")
                created_username = user.get("username")
                initial_password = data.get("initial_password")
                check(f"S1 创建学生账号 200 (实际 {r.status_code})", r.status_code == 200)
                check("S2 姓名来自 score_students",
                      user.get("name") == student_name)
                check("S3 role=member 且 must_change_password=true",
                      user.get("role") == "member" and data.get("must_change_password") is True)
                check("S4 username 非空", bool(created_username))
                check("S5 绑定学号正确", data.get("bound_student_id") == student_sid)
                check("S6 响应返回初始密码", bool(initial_password))

                # 重复创建 / 不存在学号
                r = await c.post("/api/v1/users/students", headers=admin_h,
                                 json={"student_id": student_sid})
                check(f"S7 已绑定学号重复创建 409 (实际 {r.status_code})",
                      r.status_code == 409)
                r = await c.post("/api/v1/users/students", headers=admin_h,
                                 json={"student_id": "__NO_SUCH_SID__"})
                check(f"S8 不存在学号 404 (实际 {r.status_code})", r.status_code == 404)

                if created_username and initial_password:
                    # ---------- C. 首次登录强制改密 ----------
                    r = await c.post("/api/v1/auth/login",
                                     json={"username": created_username,
                                           "password": initial_password})
                    d = r.json().get("data") or {}
                    token_a = d.get("token")
                    check(f"S9 初始密码可登录 (实际 {r.status_code})", r.status_code == 200)
                    check("S10 登录返回 must_change_password、绑定和默认权限",
                          d.get("must_change_password") is True
                          and d.get("bound_student_id") == student_sid
                          and set(d.get("score_permissions") or []) == {
                              "score:personal", "score:gpa_trend", "score:ranking_trend"})
                    h = {"Authorization": f"Bearer {token_a}"}

                    r = await c.get("/api/v1/scores/semesters", headers=h)
                    check(f"S11 未改密业务接口 403 (实际 {r.status_code})",
                          r.status_code == 403)
                    r = await c.get("/api/v1/auth/me", headers=h)
                    d = r.json().get("data") or {}
                    check("S12 白名单 /auth/me 200 且返回成绩权限",
                          r.status_code == 200
                          and "score:personal" in (d.get("score_permissions") or []))
                    r = await c.patch("/api/v1/auth/username", headers=h,
                                      json={"username": new_username})
                    check(f"S13 白名单 /auth/username 200 (实际 {r.status_code})",
                          r.status_code == 200)
                    r = await c.post("/api/v1/auth/password", headers=h,
                                     json={"old_password": initial_password,
                                           "new_password": ""})
                    check(f"S13a 空新密码 400 (实际 {r.status_code})",
                          r.status_code == 400)
                    r = await c.post("/api/v1/auth/password", headers=h,
                                     json={"old_password": initial_password,
                                           "new_password": initial_password})
                    check(f"S13b 新旧密码相同 400 (实际 {r.status_code})",
                          r.status_code == 400)
                    r = await c.get("/api/v1/auth/me", headers=h)
                    d = r.json().get("data") or {}
                    check("S13c 校验失败后仍要求改密",
                          r.status_code == 200
                          and d.get("must_change_password") is True)
                    r = await c.post("/api/v1/auth/password", headers=h,
                                     json={"old_password": "__wrong_old_password__",
                                           "new_password": new_password})
                    check(f"S14 白名单 /auth/password 错误旧密码 400 (实际 {r.status_code})",
                          r.status_code == 400)
                    r = await c.post("/api/v1/auth/password", headers=h,
                                     json={"old_password": initial_password,
                                           "new_password": new_password})
                    check(f"S15 修改密码 200 (实际 {r.status_code})", r.status_code == 200)
                    r = await c.get("/api/v1/auth/me", headers=h)
                    d = r.json().get("data") or {}
                    check("S16 改密后标记清除",
                          r.status_code == 200 and d.get("must_change_password") is False)

                    r = await c.post("/api/v1/auth/login",
                                     json={"username": new_username,
                                           "password": initial_password})
                    check(f"S17 旧密码登录失败 401 (实际 {r.status_code})",
                          r.status_code == 401)
                    r = await c.post("/api/v1/auth/login",
                                     json={"username": new_username,
                                           "password": new_password})
                    d = r.json().get("data") or {}
                    token_b = d.get("token")
                    check(f"S18 新密码登录成功 (实际 {r.status_code})",
                          r.status_code == 200 and d.get("must_change_password") is False)
                    h2 = {"Authorization": f"Bearer {token_b}"}
                    r = await c.get("/api/v1/scores/semesters", headers=h2)
                    check(f"S19 改密后业务接口 200 (实际 {r.status_code})",
                          r.status_code == 200)

        # ---------- A 的数据库校验 ----------
        async with maker() as db:
            if created_uid:
                row = (await db.execute(text(
                    'SELECT name, username, role, status, must_change_password, password_hash '
                    'FROM "user" WHERE id = :u'), {"u": created_uid})).mappings().first()
                check("S20 数据库用户存在且字段正确",
                      row is not None and row["role"] == "member" and row["status"] == 1
                      and row["name"] == student_name and row["username"] == new_username
                      and row["must_change_password"] is False)
                check("S21 数据库不保存明文初始密码",
                      row is not None and row["password_hash"] != initial_password
                      and verify_password(new_password, row["password_hash"]))
                binding = (await db.execute(text(
                    "SELECT student_id FROM score_student_bindings WHERE user_id = :u"),
                    {"u": created_uid})).scalar_one_or_none()
                check("S22 绑定关系正确", binding == student_sid)
                perms = set((await db.execute(text(
                    "SELECT permission FROM score_user_permissions WHERE user_id = :u"),
                    {"u": created_uid})).scalars().all())
                check("S23 默认三项权限正确",
                      perms == {"score:personal", "score:gpa_trend", "score:ranking_trend"})
                audits = (await db.execute(text(
                    "SELECT permission, action, reason, operator_id "
                    "FROM score_permission_audit WHERE target_user_id = :u "
                    "ORDER BY permission"), {"u": created_uid})).mappings().all()
                check("S24 三条初始化审计正确",
                      len(audits) == 3
                      and all(a["action"] == "grant" and a["reason"] == "account_init"
                              and a["operator_id"] == admin_id for a in audits)
                      and {a["permission"] for a in audits} == {
                          "score:personal", "score:gpa_trend", "score:ranking_trend"})
            else:
                check("S20-S24 创建用户校验", False, "(无 created_uid)")

        # ---------- B. 创建失败回滚（审计写入失败） ----------
        async with maker() as db:
            before_fail = await snapshot(db)

        async with maker() as db:
            raised = False
            with patch.object(ScorePermissionDAO, "add_permission_audit",
                              side_effect=RuntimeError("s5-injected-audit-failure")):
                try:
                    await StudentAccountService(db).create_account(fail_sid, admin_id)
                except RuntimeError:
                    raised = True
            check("S25 注入审计失败后创建抛出异常", raised)

        async with maker() as db:
            after_fail = await snapshot(db)
            fail_binding = (await db.execute(text(
                "SELECT 1 FROM score_student_bindings WHERE student_id = :s"),
                {"s": fail_sid})).first()
            check("S26 回滚后用户/绑定/权限/审计计数不变",
                  after_fail == before_fail)
            check("S27 回滚后无孤立绑定", fail_binding is None)

    finally:
        auth_config._secret = previous_secret
        try:
            if fixtures_ready:
                async with maker.begin() as db:
                    params = {"admin": admin_id, "student": student_sid, "failure": fail_sid}
                    await db.execute(text(
                        "DELETE FROM score_permission_audit WHERE operator_id = :admin"
                    ), params)
                    await db.execute(text(
                        'DELETE FROM "user" WHERE id = :admin OR id IN ('
                        "SELECT user_id FROM score_student_bindings "
                        "WHERE created_by = :admin AND student_id IN (:student, :failure))"
                    ), params)
                    await db.execute(text(
                        "DELETE FROM score_students WHERE student_id IN (:student, :failure)"
                    ), params)
                    after_cleanup = await snapshot(db)
                check("S28 测试后数据恢复到基线", after_cleanup == baseline)
        finally:
            await engine.dispose()

    fails = [x for x in results if not x]
    print(f"\n{len(results) - len(fails)}/{len(results)} 通过")
    return 0 if not fails else 1


def test_s5_student_account():
    assert asyncio.run(main()) == 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
