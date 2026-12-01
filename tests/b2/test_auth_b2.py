# -*- coding: utf-8 -*-
"""B2-A 身份有效性 + 管理员权限 + chat 安全边界测试（API 层）。

覆盖矩阵（对应 B2-A 指令；F 矩阵 B2-B 起按新规格调整）：
A 登录：正常 admin/member 成功；不存在用户 401；错误密码 401；停用用户 401。
B token 身份：admin/member 200；不存在用户 401；停用 admin/member 401；篡改 401；过期 401。
C 管理员权限：admin 200；member 403；伪造 JWT role=admin（库里是 member）403；停用 admin 401。
F chat 边界：B2-B 起 member 开放 POST /chat/（未授权知识库的 403 由 can_access 保证，
  见 test_b2b_ab_api.py）；非法 uuid 走业务逻辑 400；未登录 401；body 塞 user_id 不影响身份。

架构与 B1 一致：httpx AsyncClient + ASGITransport 单事件循环，不跑 lifespan
（不启动调度器/不加载 bge），与 8000 端口后端互不干扰。
管理员、普通账号和停用账号均由本次测试生成并清理。
输出只有 [PASS]/[FAIL] + 状态码，绝不打印 token/密码/账号 id/响应体。

运行：PYTHONIOENCODING=utf-8 .venv/python.exe tests/b2/test_auth_b2.py
"""
import asyncio
import secrets
import sys
import time
from pathlib import Path

LANGCHAT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(LANGCHAT))

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.db_config import test_db_url
from tests.db_isolation import redirect_app_db
from src.core.security import hash_password
from src.models.user import User

results = []


def check(name, cond):
    results.append(bool(cond))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")


async def _run_api_body(admin_id, member_id, dis_admin_id, dis_member_id, passwords, app):
    import httpx
    import jwt
    import src.core.auth_config as auth_config
    from src.core.security import create_token

    admin_h = {"Authorization": f"Bearer {create_token(admin_id, 'b2_test', 'admin')}"}
    member_h = {"Authorization": f"Bearer {create_token(member_id, 'b2_test', 'member')}"}
    ghost_h = {"Authorization": f"Bearer {create_token('b2_no_such_user_xyz', 'b2_ghost', 'member')}"}
    dis_admin_h = {"Authorization": f"Bearer {create_token(dis_admin_id, 'b2_dis', 'admin')}"}
    dis_member_h = {"Authorization": f"Bearer {create_token(dis_member_id, 'b2_dis', 'member')}"}
    forged_h = {"Authorization": f"Bearer {create_token(member_id, 'b2_test', 'admin')}"}

    tampered_token = admin_h["Authorization"].split(" ", 1)[1]
    header, payload, signature = tampered_token.split(".")
    replacement = "A" if signature[0] != "A" else "B"
    tampered_token = ".".join((header, payload, replacement + signature[1:]))
    tampered_h = {"Authorization": f"Bearer {tampered_token}"}

    expired_token = jwt.encode(
        {"sub": admin_id, "name": "b2_exp", "role": "admin",
         "exp": int(time.time()) - 60},
        auth_config._secret, algorithm="HS256",
    )
    expired_h = {"Authorization": f"Bearer {expired_token}"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:

        # ===== A 登录认证 =====
        r = await client.post("/api/v1/auth/login", json={"username": admin_id, "password": passwords[admin_id]})
        data = r.json().get("data") or {}
        check(f"A1 正常 admin 登录 200 且签发 token (实际 {r.status_code})",
              r.status_code == 200 and bool(data.get("token")))

        r = await client.post("/api/v1/auth/login", json={"username": member_id, "password": passwords[member_id]})
        data = r.json().get("data") or {}
        check(f"A2 正常 member 登录 200 且签发 token (实际 {r.status_code})",
              r.status_code == 200 and bool(data.get("token")))

        r = await client.post("/api/v1/auth/login", json={"username": "b2_no_such_user_xyz", "password": "x"})
        check(f"A3 不存在用户登录 401 (实际 {r.status_code})", r.status_code == 401)

        r = await client.post("/api/v1/auth/login", json={"username": member_id, "password": "b2_wrong_pw"})
        check(f"A4 错误密码登录 401 (实际 {r.status_code})", r.status_code == 401)

        r = await client.post("/api/v1/auth/login", json={"username": dis_member_id, "password": passwords[dis_member_id]})
        check(f"A5 停用用户登录 401（密码正确也不签发）(实际 {r.status_code})", r.status_code == 401)

        r = await client.post("/api/v1/auth/login", json={"username": admin_id, "password": passwords[admin_id]})
        user_dict = (r.json().get("data") or {}).get("user") or {}
        check("A6 登录响应不含密码哈希（user 只有 id/name/role）",
              set(user_dict.keys()) == {"id", "name", "role"})

        # ===== B token 身份检查（/auth/me 作探针）=====
        r = await client.get("/api/v1/auth/me", headers=admin_h)
        check(f"B1 正常 admin token 200 (实际 {r.status_code})", r.status_code == 200)
        r = await client.get("/api/v1/auth/me", headers=member_h)
        check(f"B2 正常 member token 200 (实际 {r.status_code})", r.status_code == 200)
        r = await client.get("/api/v1/auth/me", headers=ghost_h)
        check(f"B3 不存在用户 token 401 (实际 {r.status_code})", r.status_code == 401)
        r = await client.get("/api/v1/auth/me", headers=dis_admin_h)
        check(f"B4 停用 admin token 401 (实际 {r.status_code})", r.status_code == 401)
        r = await client.get("/api/v1/auth/me", headers=dis_member_h)
        check(f"B5 停用 member token 401 (实际 {r.status_code})", r.status_code == 401)
        r = await client.get("/api/v1/auth/me", headers=tampered_h)
        check(f"B6 篡改 token 401 (实际 {r.status_code})", r.status_code == 401)
        r = await client.get("/api/v1/auth/me", headers=expired_h)
        check(f"B7 过期 token 401 (实际 {r.status_code})", r.status_code == 401)

        # ===== C 管理员权限（GET /collections/ 作 admin 端点探针）=====
        r = await client.get("/api/v1/collections/", headers=admin_h)
        check(f"C1 正常 admin 访问管理接口 200 (实际 {r.status_code})", r.status_code == 200)
        r = await client.get("/api/v1/collections/", headers=member_h)
        check(f"C2 member 访问管理接口 403 (实际 {r.status_code})", r.status_code == 403)
        r = await client.get("/api/v1/collections/", headers=forged_h)
        check(f"C3 伪造 JWT role=admin、库里是 member → 403 (实际 {r.status_code})", r.status_code == 403)
        r = await client.get("/api/v1/collections/", headers=dis_admin_h)
        check(f"C4 停用 admin 访问管理接口 401 (实际 {r.status_code})", r.status_code == 401)

        # ===== F chat 安全边界 =====
        r = await client.post("/api/v1/chat/",
                              json={"message": "hi", "collection_id": "not-a-uuid"},
                              headers=admin_h)
        ok = r.status_code == 200 and (r.json().get("code") == 400)
        check(f"F1 admin POST /chat/ 进入业务逻辑（非法 uuid → HTTP200/code400）(实际 {r.status_code})", ok)

        r = await client.post("/api/v1/chat/",
                              json={"message": "hi", "collection_id": "not-a-uuid"},
                              headers=member_h)
        ok = r.status_code == 200 and (r.json().get("code") == 400)
        check(f"F2 member POST /chat/ 进入业务逻辑（B2-B 开放，非法 uuid → HTTP200/code400）(实际 {r.status_code})", ok)

        r = await client.post("/api/v1/chat/", json={"message": "hi", "collection_id": "not-a-uuid"})
        check(f"F3 未登录 POST /chat/ 401 (实际 {r.status_code})", r.status_code == 401)

        r = await client.post("/api/v1/chat/",
                              json={"message": "hi", "collection_id": "not-a-uuid",
                                    "user_id": member_id},
                              headers=admin_h)
        ok = r.status_code == 200 and (r.json().get("code") == 400)
        check(f"F4a admin 请求体塞 user_id 被忽略（与不带字段同结果）(实际 {r.status_code})", ok)

        r = await client.post("/api/v1/chat/",
                              json={"message": "hi", "collection_id": "not-a-uuid",
                                    "user_id": admin_id},
                              headers=member_h)
        ok = r.status_code == 200 and (r.json().get("code") == 400)
        check(f"F4b member 请求体冒充 admin user_id 被忽略（身份只取 token，B2-B 开放后走 member 业务逻辑）(实际 {r.status_code})", ok)


async def main():
    from src.core import auth_config
    from src.main import app

    results.clear()
    url = test_db_url()
    engine = create_async_engine(url, hide_parameters=True)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    ids = tuple(f"b2_{secrets.token_hex(12)}" for _ in range(4))
    passwords = {uid: secrets.token_urlsafe(24) for uid in ids}
    previous_secret = auth_config._secret
    created = False
    try:
        async with maker.begin() as db:
            db.add_all([
                User(id=uid, username=uid, name="合成回归账号", role=role,
                     status=status, password_hash=hash_password(passwords[uid]))
                for uid, role, status in zip(ids, ("admin", "member", "admin", "member"),
                                             (1, 1, 0, 0), strict=True)
            ])
        created = True
        auth_config._secret = secrets.token_bytes(32)
        async with redirect_app_db(app, maker, url):
            await _run_api_body(*ids, passwords, app)
    finally:
        auth_config._secret = previous_secret
        try:
            if created:
                async with maker.begin() as db:
                    await db.execute(delete(User).where(User.id.in_(ids)))
                    left = await db.scalar(select(func.count()).select_from(User).where(User.id.in_(ids)))
                check("清理后临时账号归零", left == 0)
        finally:
            await engine.dispose()

    passed = sum(results)
    print(f"\n{passed}/{len(results)} 通过")
    return int(passed != len(results))


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
