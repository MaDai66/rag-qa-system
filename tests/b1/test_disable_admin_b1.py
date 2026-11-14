# -*- coding: utf-8 -*-
"""B1 收尾：require_db_admin 停用状态校验测试。

验证矩阵（对应 B1 收尾指令）：
1 正常启用的真实 admin：允许（授权成功）。
2 status=0 的 admin：拒绝（B2-A 起由 get_current_user 先行 401）。
3 status=2（不等于 1）的 admin：拒绝（B2-A 起 401）。
4 member：拒绝（403）。
5 用户不存在（token 合法但库里没人）：拒绝（B2-A 起 401）。
6 伪造 JWT role=admin、库里实为 member：拒绝（403）。
7 真实 admin 的授权/撤销链路仍通。

临时数据：假 admin 账号 b1_admin_disabled(status=0)、b1_admin_status2(status=2)、
假 member b1_disable_member、随机 uuid 假知识库；结束由 psycopg 同步清理。
真实 admin 全程只读（只取 id 做布尔断言，不打印任何字段值、不做任何修改）。
与 8000 端口后端互不干扰：ASGITransport 不跑 lifespan，不启动调度器/不加载 bge。
auth_secret：从 data_dictionary 读入模块缓存（与 init_secret 路径一致），值绝不打印。

运行：PYTHONIOENCODING=utf-8 .venv/python.exe tests/b1/test_disable_admin_b1.py
"""
import asyncio
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

LANGCHAT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(LANGCHAT))

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.config.loader import load_yaml_config
from src.models.collection import Collection
from src.models.user import User

TEMP_ADMIN0 = "b1_admin_disabled"
TEMP_ADMIN2 = "b1_admin_status2"
TEMP_MEMBER = "b1_disable_member"
TEMP_COL = uuid4()

results = []


def check(name, cond):
    results.append((name, bool(cond)))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")


async def setup():
    """先取真实 admin id（必须在插入临时 admin 之前，否则按 role 查询不唯一），
    再建临时数据。"""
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
            assert admin_id is not None, "库中无 admin 账号"

            db.add_all([
                User(id=TEMP_ADMIN0, name="b1停用管理员临时账号", username=TEMP_ADMIN0,
                     password_hash="b1_fake_hash", role="admin", status=0),
                User(id=TEMP_ADMIN2, name="b1状态异常管理员临时账号", username=TEMP_ADMIN2,
                     password_hash="b1_fake_hash", role="admin", status=2),
                User(id=TEMP_MEMBER, name="b1停用测试临时会员", username=TEMP_MEMBER,
                     password_hash="b1_fake_hash", role="member", status=1),
                Collection(uuid=TEMP_COL, name="b1停用测试临时知识库",
                           create_time=datetime.now(timezone.utc)),
            ])
            await db.commit()
    finally:
        await engine.dispose()
    return admin_id


def sync_cleanup(url: str):
    """同步 psycopg 清理临时数据 + 数量断言（与 ASGITransport 的事件循环无交集）。"""
    import psycopg
    parsed = urllib.parse.urlparse(url)
    conn_str = (f"user={parsed.username} password={parsed.password} "
                f"host={parsed.hostname} port={parsed.port} dbname={parsed.path.lstrip('/')}")
    with psycopg.connect(conn_str, autocommit=True) as conn:
        grants = conn.execute(
            "SELECT count(*) FROM user_collection WHERE user_id = %s OR collection_id = %s",
            (TEMP_MEMBER, TEMP_COL),
        ).fetchone()[0]
        check("测试结束临时授权行数为 0", grants == 0)
        conn.execute("DELETE FROM collection WHERE uuid = %s", (TEMP_COL,))
        conn.execute(
            'DELETE FROM "user" WHERE id IN (%s, %s, %s)',
            (TEMP_ADMIN0, TEMP_ADMIN2, TEMP_MEMBER),
        )
        left = conn.execute(
            'SELECT count(*) FROM "user" WHERE id IN (%s, %s, %s)',
            (TEMP_ADMIN0, TEMP_ADMIN2, TEMP_MEMBER),
        ).fetchone()[0]
        check("清理后临时账号归零", left == 0)


async def run_api(admin_id: str):
    """httpx AsyncClient + ASGITransport 单事件循环，全部 7 类断言。"""
    import httpx2
    from src.core.security import create_token
    from src.main import app  # 导入即建 engine（不连库）；db url 日志行由运行方 grep 过滤

    real_admin_h = {"Authorization": f"Bearer {create_token(admin_id, 'b1_real_admin', 'admin')}"}
    disabled_h = {"Authorization": f"Bearer {create_token(TEMP_ADMIN0, 'b1_adm0', 'admin')}"}
    status2_h = {"Authorization": f"Bearer {create_token(TEMP_ADMIN2, 'b1_adm2', 'admin')}"}
    member_h = {"Authorization": f"Bearer {create_token(TEMP_MEMBER, 'b1_mbr', 'member')}"}
    forged_h = {"Authorization": f"Bearer {create_token(TEMP_MEMBER, 'b1_mbr', 'admin')}"}
    ghost_h = {"Authorization": f"Bearer {create_token('b1_no_such_admin', 'b1_ghost', 'admin')}"}

    base = "/api/v1/grants"
    body = {"user_id": TEMP_MEMBER, "collection_id": str(TEMP_COL), "permission": "read"}

    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:

        # 1 + 7 正常启用的真实 admin：授权成功
        r = await client.post(base + "/", json=body, headers=real_admin_h)
        ok = r.status_code == 200 and r.json().get("data", {}).get("result") == "created"
        check(f"真实 admin(启用) 授权成功 (实际 {r.status_code})", ok)

        # 2 status=0 的 admin 拒绝（B2-A 起由 get_current_user 先行 401）
        r = await client.post(base + "/", json=body, headers=disabled_h)
        check(f"status=0 的 admin 拒绝 401 (实际 {r.status_code})", r.status_code == 401)

        # 3 status=2（不等于 1）的 admin 拒绝（B2-A 起 401）
        r = await client.post(base + "/", json=body, headers=status2_h)
        check(f"status=2 的 admin 拒绝 401 (实际 {r.status_code})", r.status_code == 401)

        # 4 member 拒绝
        r = await client.post(base + "/", json=body, headers=member_h)
        check(f"member 拒绝 (实际 {r.status_code})", r.status_code == 403)

        # 5 用户不存在（token 合法但库里没人）拒绝（B2-A 起 401）
        r = await client.post(base + "/", json=body, headers=ghost_h)
        check(f"不存在的用户拒绝 401 (实际 {r.status_code})", r.status_code == 401)

        # 6 伪造 JWT role=admin、库里实为 member 拒绝
        r = await client.post(base + "/", json=body, headers=forged_h)
        check(f"伪造 admin role 拒绝 (实际 {r.status_code})", r.status_code == 403)

        # 7 真实 admin 撤销链路仍通
        r = await client.delete(
            base + "/",
            params={"user_id": TEMP_MEMBER, "collection_id": str(TEMP_COL)},
            headers=real_admin_h,
        )
        ok = r.status_code == 200 and r.json().get("data", {}).get("revoked") is True
        check(f"真实 admin 撤销成功 (实际 {r.status_code})", ok)


if __name__ == "__main__":
    admin_id = asyncio.run(setup())
    conf = load_yaml_config(str(LANGCHAT / "conf.yaml"))
    url = conf["db"]["url"]
    try:
        asyncio.run(run_api(admin_id))
    finally:
        sync_cleanup(url)
    fails = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(fails)}/{len(results)} 通过")
    sys.exit(1 if fails else 0)
