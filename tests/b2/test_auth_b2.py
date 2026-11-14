# -*- coding: utf-8 -*-
"""B2-A 身份有效性 + 管理员权限 + chat 安全边界测试（API 层）。

覆盖矩阵（对应 B2-A 指令；F 矩阵 B2-B 起按新规格调整）：
A 登录：正常 admin/member 成功；不存在用户 401；错误密码 401；停用用户 401。
B token 身份：admin/member 200；不存在用户 401；停用 admin/member 401；篡改 401；过期 401。
C 管理员权限：admin 200；member 403；伪造 JWT role=admin（库里是 member）403；停用 admin 401。
F chat 边界：B2-B 起 member 开放 POST /chat/（未授权知识库的 403 由 can_access 保证，
  见 test_b2b_ab_api.py）；非法 uuid 走业务逻辑 400；未登录 401；body 塞 user_id 不影响身份。

架构与 B1 一致：httpx2 AsyncClient + ASGITransport 单事件循环，不跑 lifespan
（不启动调度器/不加载 bge），与 8000 端口后端互不干扰。
临时数据：假账号 b2_disabled_member(status=0)、b2_disabled_admin(status=0)，
结束由 psycopg 同步清理。真实 admin/member 只用于登录与发 token（只读，不修改）。
输出只有 [PASS]/[FAIL] + 状态码，绝不打印 token/密码/账号 id/响应体。

运行：PYTHONIOENCODING=utf-8 .venv/python.exe tests/b2/test_auth_b2.py
"""
import asyncio
import json
import os
import sys
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

LANGCHAT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(LANGCHAT))

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.config.loader import load_yaml_config
from src.core.security import hash_password
from src.models.user import User

TEMP_DIS_MEMBER = "b2_disabled_member"
TEMP_DIS_ADMIN = "b2_disabled_admin"
TEMP_PW = "b2_dis_pw"

# 真实 admin/member 的登录密码从环境变量读取（Push 前安全修复 A）：
# 测试文件不含任何真实凭据；未设置时测试明确失败并提示配置方法。
ADMIN_PW = os.getenv("TEST_ADMIN_PASSWORD", "")
MEMBER_PW = os.getenv("TEST_MEMBER_PASSWORD", "")

results = []


def check(name, cond):
    results.append(bool(cond))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")


async def setup():
    """取真实 admin/member id + 建两个停用临时账号（member 带真实 bcrypt 哈希）。"""
    import src.core.auth_config as auth_config
    from src.services.data_dictionary_service import DataDictionaryService

    conf = load_yaml_config(str(LANGCHAT / "conf.yaml"))
    url = conf["db"]["url"]  # 含口令，绝不打印
    engine = create_async_engine(url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            record = await DataDictionaryService(db).get_by_key(auth_config.AUTH_SECRET_KEY)
            assert record is not None and record.value, "data_dictionary 无 auth_secret"
            auth_config._secret = record.value.encode("utf-8")

            admin_id = (await db.execute(
                select(User.id).where(User.role == "admin")
            )).scalar_one_or_none()
            member_id = (await db.execute(
                select(User.id).where(User.role == "member")
            )).scalar_one_or_none()
            assert admin_id is not None, "库中无 admin 账号"
            assert member_id is not None, "库中无 member 账号"

            db.add_all([
                User(id=TEMP_DIS_MEMBER, name="b2停用会员临时账号", username=TEMP_DIS_MEMBER,
                     password_hash=hash_password(TEMP_PW), role="member", status=0,
                     create_time=datetime.now(timezone.utc)),
                User(id=TEMP_DIS_ADMIN, name="b2停用管理员临时账号", username=TEMP_DIS_ADMIN,
                     password_hash="b2_fake_hash", role="admin", status=0,
                     create_time=datetime.now(timezone.utc)),
            ])
            await db.commit()
    finally:
        await engine.dispose()
    return admin_id, member_id


def sync_cleanup(url: str):
    """同步 psycopg 清理两个临时账号 + 数量断言。"""
    import psycopg
    parsed = urllib.parse.urlparse(url)
    conn_str = (f"user={parsed.username} password={parsed.password} "
                f"host={parsed.hostname} port={parsed.port} dbname={parsed.path.lstrip('/')}")
    with psycopg.connect(conn_str, autocommit=True) as conn:
        conn.execute('DELETE FROM "user" WHERE id IN (%s, %s)', (TEMP_DIS_MEMBER, TEMP_DIS_ADMIN))
        left = conn.execute(
            'SELECT count(*) FROM "user" WHERE id IN (%s, %s)',
            (TEMP_DIS_MEMBER, TEMP_DIS_ADMIN),
        ).fetchone()[0]
        check("清理后临时账号归零", left == 0)


async def run_api(admin_id: str, member_id: str):
    if not ADMIN_PW or not MEMBER_PW:
        print("[STOP] 未设置 TEST_ADMIN_PASSWORD / TEST_MEMBER_PASSWORD 环境变量")
        print("  本地运行方式（值不写入任何文件、不会被打印）：")
        print("  export TEST_ADMIN_PASSWORD=<admin密码> && export TEST_MEMBER_PASSWORD=<member密码>")
        sys.exit(2)

    import httpx2
    import jwt
    import src.core.auth_config as auth_config
    from src.core.security import create_token
    from src.main import app  # 导入即建 engine（不连库）；db url 日志行由运行方 grep 过滤

    admin_h = {"Authorization": f"Bearer {create_token(admin_id, 'b2_test', 'admin')}"}
    member_h = {"Authorization": f"Bearer {create_token(member_id, 'b2_test', 'member')}"}
    ghost_h = {"Authorization": f"Bearer {create_token('b2_no_such_user_xyz', 'b2_ghost', 'member')}"}
    dis_admin_h = {"Authorization": f"Bearer {create_token(TEMP_DIS_ADMIN, 'b2_dis', 'admin')}"}
    dis_member_h = {"Authorization": f"Bearer {create_token(TEMP_DIS_MEMBER, 'b2_dis', 'member')}"}
    forged_h = {"Authorization": f"Bearer {create_token(member_id, 'b2_test', 'admin')}"}

    tampered_token = admin_h["Authorization"].split(" ", 1)[1]
    tampered_token = tampered_token[:-1] + ("a" if tampered_token[-1] != "a" else "b")
    tampered_h = {"Authorization": f"Bearer {tampered_token}"}

    expired_token = jwt.encode(
        {"sub": admin_id, "name": "b2_exp", "role": "admin",
         "exp": int(time.time()) - 60},
        auth_config._secret, algorithm="HS256",
    )
    expired_h = {"Authorization": f"Bearer {expired_token}"}

    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:

        # ===== A 登录认证 =====
        r = await client.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN_PW})
        data = r.json().get("data") or {}
        check(f"A1 正常 admin 登录 200 且签发 token (实际 {r.status_code})",
              r.status_code == 200 and bool(data.get("token")))

        r = await client.post("/api/v1/auth/login", json={"username": "member", "password": MEMBER_PW})
        data = r.json().get("data") or {}
        check(f"A2 正常 member 登录 200 且签发 token (实际 {r.status_code})",
              r.status_code == 200 and bool(data.get("token")))

        r = await client.post("/api/v1/auth/login", json={"username": "b2_no_such_user_xyz", "password": "x"})
        check(f"A3 不存在用户登录 401 (实际 {r.status_code})", r.status_code == 401)

        r = await client.post("/api/v1/auth/login", json={"username": "member", "password": "b2_wrong_pw"})
        check(f"A4 错误密码登录 401 (实际 {r.status_code})", r.status_code == 401)

        r = await client.post("/api/v1/auth/login", json={"username": TEMP_DIS_MEMBER, "password": TEMP_PW})
        check(f"A5 停用用户登录 401（密码正确也不签发）(实际 {r.status_code})", r.status_code == 401)

        r = await client.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN_PW})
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


if __name__ == "__main__":
    admin_id, member_id = asyncio.run(setup())
    conf = load_yaml_config(str(LANGCHAT / "conf.yaml"))
    url = conf["db"]["url"]
    try:
        asyncio.run(run_api(admin_id, member_id))
    finally:
        sync_cleanup(url)
    fails = [ok for ok in results if not ok]
    print(f"\n{len(results) - len(fails)}/{len(results)} 通过")
    sys.exit(1 if fails else 0)
