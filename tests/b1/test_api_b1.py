# -*- coding: utf-8 -*-
"""B1 API 测试：授权管理接口 + 原有业务回归。

验证方式：FastAPI TestClient 进程内跑（不用 with，不触发 lifespan → 不启动调度器、
不加载 bge 模型、不起第二个服务进程）。8000 端口运行中的旧后端不受影响、不重启。

auth_secret：从 data_dictionary 读取后写入模块缓存（与 init_secret 加载路径一致），
值绝不打印。临时数据：假账号 b1_api_member、随机 uuid 假知识库，结束由 psycopg 同步清理。

输出只含 [PASS]/[FAIL] + 状态码 + 布尔值，不打印任何真实姓名/正文/响应体。

运行：PYTHONIOENCODING=utf-8 .venv/python.exe tests/b1/test_api_b1.py
"""
import asyncio
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

LANGCHAT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(LANGCHAT))

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.config.loader import load_yaml_config
from src.models.collection import Collection
from src.models.user import User
from src.models.user_collection import UserCollection

TEMP_USER = "b1_api_member"
TEMP_COL = uuid4()

results = []


def check(name, cond):
    results.append((name, bool(cond)))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")


async def setup():
    """读密钥到模块缓存 + 取 admin/member 的 id + 建临时数据（独立引擎，只在本事件循环用）。"""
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

            db.add(User(id=TEMP_USER, name="b1接口临时账号", username=TEMP_USER,
                        password_hash="b1_fake_hash", role="member", status=1))
            db.add(Collection(uuid=TEMP_COL, name="b1接口临时知识库",
                              create_time=datetime.now(timezone.utc)))
            await db.commit()
    finally:
        await engine.dispose()
    return admin_id, member_id


def sync_cleanup(url: str):
    """同步 psycopg 清理临时数据 + 数量断言（与 TestClient 的事件循环无交集）。"""
    import psycopg
    parsed = urllib.parse.urlparse(url)
    conn_str = (f"user={parsed.username} password={parsed.password} "
                f"host={parsed.hostname} port={parsed.port} dbname={parsed.path.lstrip('/')}")
    with psycopg.connect(conn_str, autocommit=True) as conn:
        grant_rows = conn.execute(
            "SELECT count(*) FROM user_collection WHERE user_id = %s OR collection_id = %s",
            (TEMP_USER, TEMP_COL),
        ).fetchone()[0]
        check("接口测试结束后临时授权行数为 0", grant_rows == 0)
        conn.execute("DELETE FROM collection WHERE uuid = %s", (TEMP_COL,))
        conn.execute('DELETE FROM "user" WHERE id = %s', (TEMP_USER,))
        left = conn.execute(
            "SELECT count(*) FROM user_collection WHERE user_id = %s OR collection_id = %s",
            (TEMP_USER, TEMP_COL),
        ).fetchone()[0]
        check("清理后临时数据归零", left == 0)


async def run_api(admin_id: str, member_id: str, url: str):
    """httpx AsyncClient + ASGITransport：所有请求跑在同一个事件循环里。

    不用 TestClient：新版 starlette 的 TestClient 每个请求新建一个 portal 事件循环，
    asyncpg 连接池绑定第一个请求的循环，第二个请求复用连接必炸（proactor=None）。
    ASGITransport 不跑 lifespan（不启动调度器、不加载 bge），与运行中的后端互不干扰。
    """
    import httpx2
    from src.core.security import create_token
    from src.main import app  # 导入即建 engine（不连库）；db url 日志行由运行方 grep 过滤

    admin_h = {"Authorization": f"Bearer {create_token(admin_id, 'b1_test_admin', 'admin')}"}
    member_h = {"Authorization": f"Bearer {create_token(member_id, 'b1_test_member', 'member')}"}
    forged_h = {"Authorization": f"Bearer {create_token(member_id, 'b1_forged', 'admin')}"}

    base = "/api/v1/grants"
    col = str(TEMP_COL)

    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:

        # 1 未登录 → 401
        r = await client.post(base + "/", json={"user_id": TEMP_USER, "collection_id": col, "permission": "read"})
        check(f"未登录调用授权接口 401 (实际 {r.status_code})", r.status_code == 401)

        # 2 member → 403
        r = await client.post(base + "/", json={"user_id": TEMP_USER, "collection_id": col, "permission": "read"}, headers=member_h)
        check(f"member 调用授权接口 403 (实际 {r.status_code})", r.status_code == 403)

        # 3 伪造 role=admin 的 token（token 说 admin，库里是 member）→ 403
        r = await client.post(base + "/", json={"user_id": TEMP_USER, "collection_id": col, "permission": "read"}, headers=forged_h)
        check(f"伪造 admin 角色 token 403（数据库角色核验生效）(实际 {r.status_code})", r.status_code == 403)

        # 4 admin 授予 read → 成功
        r = await client.post(base + "/", json={"user_id": TEMP_USER, "collection_id": col, "permission": "read"}, headers=admin_h)
        ok = r.status_code == 200 and r.json().get("data", {}).get("result") == "created"
        check(f"admin 授予 read 成功 (实际 {r.status_code})", ok)

        # 5 admin 重复授予 read → 成功且 result=already_authorized
        r = await client.post(base + "/", json={"user_id": TEMP_USER, "collection_id": col, "permission": "read"}, headers=admin_h)
        ok = r.status_code == 200 and r.json().get("data", {}).get("result") == "already_authorized"
        check(f"admin 重复授予幂等 (实际 {r.status_code})", ok)

        # 6 非法 permission 三种 → 400
        for p in ("write", "manage", "invalid"):
            r = await client.post(base + "/", json={"user_id": TEMP_USER, "collection_id": col, "permission": p}, headers=admin_h)
            check(f"授予 permission={p} → 400 (实际 {r.status_code})", r.status_code == 400)

        # 7 不存在的 user_id → 400
        r = await client.post(base + "/", json={"user_id": "b1_no_such_user", "collection_id": col, "permission": "read"}, headers=admin_h)
        check(f"授予不存在 user_id → 400 (实际 {r.status_code})", r.status_code == 400)

        # 8 不存在的 collection_id → 400
        r = await client.post(base + "/", json={"user_id": TEMP_USER, "collection_id": str(uuid4()), "permission": "read"}, headers=admin_h)
        check(f"授予不存在 collection_id → 400 (实际 {r.status_code})", r.status_code == 400)

        # 9 admin 给 admin 授权 → 400（不允许）
        r = await client.post(base + "/", json={"user_id": admin_id, "collection_id": col, "permission": "read"}, headers=admin_h)
        check(f"给 admin 建授权记录 → 400 (实际 {r.status_code})", r.status_code == 400)

        # 10 admin 撤销 → 成功 revoked=True
        r = await client.delete(base + "/", params={"user_id": TEMP_USER, "collection_id": col}, headers=admin_h)
        ok = r.status_code == 200 and r.json().get("data", {}).get("revoked") is True
        check(f"admin 撤销成功 (实际 {r.status_code})", ok)

        # 11 admin 重复撤销 → 明确业务结果，不是 500
        r = await client.delete(base + "/", params={"user_id": TEMP_USER, "collection_id": col}, headers=admin_h)
        ok = r.status_code == 200 and r.json().get("data", {}).get("revoked") is False
        check(f"admin 重复撤销返回明确结果 (实际 {r.status_code})", ok)

        # 12 admin 查询授权列表 → 200（列表此时为空，只断状态码）
        r = await client.get(base + f"/collection/{col}", headers=admin_h)
        check(f"admin 查询知识库授权名单 200 (实际 {r.status_code})", r.status_code == 200)
        r = await client.get(base + f"/user/{TEMP_USER}", headers=admin_h)
        check(f"admin 查询用户授权列表 200 (实际 {r.status_code})", r.status_code == 200)

        # 13 member 查询授权列表 → 403；14 未登录 → 401
        r = await client.get(base + f"/collection/{col}", headers=member_h)
        check(f"member 查询授权列表 403 (实际 {r.status_code})", r.status_code == 403)
        r = await client.get(base + f"/collection/{col}")
        check(f"未登录查询授权列表 401 (实际 {r.status_code})", r.status_code == 401)

        # ===== 原有业务回归 =====
        r = await client.post("/api/v1/chat/", json={"message": "hi", "collection_id": col}, headers=member_h)
        check(f"回归: member 调用 POST /chat/ 仍 403 (实际 {r.status_code})", r.status_code == 403)

        r = await client.get("/api/v1/collections/", headers=member_h)
        check(f"回归: member 调用 GET /collections/ 仍 403 (实际 {r.status_code})", r.status_code == 403)
        r = await client.get("/api/v1/collections/", headers=admin_h)
        check(f"回归: admin 调用 GET /collections/ 仍 200 (实际 {r.status_code})", r.status_code == 200)

        r = await client.get("/api/v1/files/", headers=member_h)
        # B3-B2 起 member 对 GET /files/ 受控开放：无 collection_id 一律 400 拒绝，
        # 带未授权库 403 同文案（见 tests/b3/test_b3b2_files.py）；不再是无差别 403。
        check(f"回归: member 调用 GET /files/ 缺 collection_id 被拒 400 (实际 {r.status_code})", r.status_code == 400)

        r = await client.get(f"/api/v1/chunks/chunk/{uuid4()}", headers=member_h)
        check(f"回归: member 调用 GET /chunks/chunk/ 仍 403 (实际 {r.status_code})", r.status_code == 403)

        r = await client.post("/api/v1/auth/login", json={"username": "b1_no_such_user", "password": "b1_fake_pw"})
        check(f"回归: 登录接口存活（错误凭证 401）(实际 {r.status_code})", r.status_code == 401)

        r = await client.get("/api/v1/auth/me", headers=member_h)
        check(f"回归: member 调用 GET /auth/me 仍 200 (实际 {r.status_code})", r.status_code == 200)


if __name__ == "__main__":
    admin_id, member_id = asyncio.run(setup())
    conf = load_yaml_config(str(LANGCHAT / "conf.yaml"))
    url = conf["db"]["url"]
    try:
        asyncio.run(run_api(admin_id, member_id, url))
    finally:
        sync_cleanup(url)
    fails = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(fails)}/{len(results)} 通过")
    sys.exit(1 if fails else 0)
