# -*- coding: utf-8 -*-
"""B3-B1 授权知识库列表测试（API 层，进程内 ASGITransport）。

覆盖：
- member 无授权 -> /collections/my 空列表
- member 有 1/多个授权 -> 只返回这些知识库，未授权库不出现
- 返回字段只有 uuid/name/create_time（不含 cmetadata）
- 撤销授权后同一 token 立即消失（实时性）
- admin /collections/ 原行为不变；admin /collections/my 返回全部
- 不存在用户 token -> 401

虚拟数据 b3b1_ 前缀 + 随机 uuid，结束由 psycopg 同步清理，零残留。
输出只有 [PASS]/[FAIL] + 状态码，绝不打印 token/密码。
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

from tests.db_config import test_db_url
from tests.db_isolation import redirect_app_db
from src.core.security import hash_password
from src.models.collection import Collection
from src.models.user import User
from src.models.user_collection import UserCollection

MEMBER = "b3b1_member"
PW = "b3b1_pw"
results = []


def check(name, cond):
    results.append(bool(cond))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")


async def setup():
    """建虚拟 member + 两个虚拟知识库（不建授权，授权由测试主体动态增删）。"""
    import src.core.auth_config as auth_config
    from src.services.data_dictionary_service import DataDictionaryService

    url = test_db_url()
    engine = create_async_engine(url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    col_a = uuid4()
    col_b = uuid4()
    try:
        async with maker() as db:
            record = await DataDictionaryService(db).get_by_key(auth_config.AUTH_SECRET_KEY)
            assert record is not None and record.value, "data_dictionary 无 auth_secret"
            auth_config._secret = record.value.encode("utf-8")

            db.add_all([
                User(id=MEMBER, name="b3b1测试会员", username=MEMBER,
                     password_hash=hash_password(PW), role="member", status=1,
                     create_time=datetime.now(timezone.utc)),
                Collection(uuid=col_a, name="b3b1_库A", create_time=datetime.now(timezone.utc)),
                Collection(uuid=col_b, name="b3b1_库B", create_time=datetime.now(timezone.utc)),
            ])
            await db.commit()
    finally:
        await engine.dispose()
    return str(col_a), str(col_b)


def sync_cleanup(url: str, col_a: str, col_b: str):
    """同步 psycopg 清理虚拟授权/知识库/用户 + 归零断言。"""
    import psycopg
    parsed = urllib.parse.urlparse(url)
    conn_str = (f"user={parsed.username} password={parsed.password} "
                f"host={parsed.hostname} port={parsed.port} dbname={parsed.path.lstrip('/')}")
    with psycopg.connect(conn_str, autocommit=True) as conn:
        conn.execute("DELETE FROM user_collection WHERE user_id = %s", (MEMBER,))
        conn.execute("DELETE FROM collection WHERE uuid IN (%s, %s)", (col_a, col_b))
        conn.execute('DELETE FROM "user" WHERE id = %s', (MEMBER,))
        left = conn.execute(
            'SELECT (SELECT count(*) FROM user_collection WHERE user_id = %s)'
            ' + (SELECT count(*) FROM collection WHERE uuid IN (%s, %s))'
            ' + (SELECT count(*) FROM "user" WHERE id = %s)',
            (MEMBER, col_a, col_b, MEMBER),
        ).fetchone()[0]
        check("清理后虚拟授权/知识库/用户归零", left == 0)


async def _run_api_body(col_a: str, col_b: str, app):
    import httpx
    import src.core.auth_config as auth_config
    from src.core.security import create_token

    member_h = {"Authorization": f"Bearer {create_token(MEMBER, 'b3b1', 'member')}"}
    admin_h = {"Authorization": f"Bearer {create_token('4f6044d0-68c2-4058-97c2-c92360a1647c', 'b3b1', 'admin')}"}
    ghost_h = {"Authorization": f"Bearer {create_token('b3b1_no_such_user', 'b3b1', 'member')}"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. member 无授权 -> 空列表
        r = await client.get("/api/v1/collections/my", headers=member_h)
        rows = (r.json().get("data") or []) if r.status_code == 200 else None
        check(f"B1-1 member 无授权 /my 返回空列表 (实际 {r.status_code})",
              r.status_code == 200 and rows == [])

        # 2. 授予 colA -> 只含 colA
        r = await client.post("/api/v1/grants/", headers=admin_h, json={
            "user_id": MEMBER, "collection_id": col_a, "permission": "read"})
        check(f"B1-2 授权 colA 成功 (实际 {r.status_code})", r.status_code == 200)
        r = await client.get("/api/v1/collections/my", headers=member_h)
        rows = (r.json().get("data") or []) if r.status_code == 200 else None
        uuids = {row["uuid"] for row in rows} if rows else set()
        check("B1-3 member /my 只含 colA", uuids == {col_a})

        # 3. 再授 colB -> 两个都返回
        await client.post("/api/v1/grants/", headers=admin_h, json={
            "user_id": MEMBER, "collection_id": col_b, "permission": "read"})
        r = await client.get("/api/v1/collections/my", headers=member_h)
        rows = (r.json().get("data") or []) if r.status_code == 200 else None
        uuids = {row["uuid"] for row in rows} if rows else set()
        check("B1-4 member /my 返回 colA+colB", uuids == {col_a, col_b})

        # 4. 字段裁剪：只有 uuid/name/create_time，无 cmetadata
        r = await client.get("/api/v1/collections/my", headers=member_h)
        rows = (r.json().get("data") or []) if r.status_code == 200 else []
        field_ok = all(set(row.keys()) == {"uuid", "name", "create_time"} for row in rows) and bool(rows)
        check("B1-5 /my 返回字段仅 uuid/name/create_time（无 cmetadata）", field_ok)

        # 5. 撤销 colA -> 同 token 立即只剩 colB
        r = await client.delete(
            f"/api/v1/grants/?user_id={urllib.parse.quote(MEMBER)}&collection_id={col_a}",
            headers=admin_h)
        check(f"B1-6 撤销 colA 成功 (实际 {r.status_code})", r.status_code == 200)
        r = await client.get("/api/v1/collections/my", headers=member_h)
        rows = (r.json().get("data") or []) if r.status_code == 200 else None
        uuids = {row["uuid"] for row in rows} if rows else set()
        check("B1-7 撤权后同 token /my 立即只剩 colB", uuids == {col_b})

        # 6. admin /collections/ 原行为不变（全量，含虚拟库）
        r = await client.get("/api/v1/collections/", headers=admin_h)
        rows = (r.json().get("data") or []) if r.status_code == 200 else None
        admin_uuids = {row["uuid"] for row in rows} if rows else set()
        check("B1-8 admin /collections/ 全量（含 colA/colB）",
              r.status_code == 200 and {col_a, col_b} <= admin_uuids)

        # 7. admin /collections/my 返回全部
        r = await client.get("/api/v1/collections/my", headers=admin_h)
        rows = (r.json().get("data") or []) if r.status_code == 200 else None
        my_uuids = {row["uuid"] for row in rows} if rows else set()
        check("B1-9 admin /my 返回全部（含 colA/colB）",
              r.status_code == 200 and {col_a, col_b} <= my_uuids)

        # 8. 不存在用户 token -> 401
        r = await client.get("/api/v1/collections/my", headers=ghost_h)
        check(f"B1-10 不存在用户 /my 401 (实际 {r.status_code})", r.status_code == 401)

        # 9. member 调 admin 端点 /collections/{uuid} 仍 403（边界不削弱）
        r = await client.get(f"/api/v1/collections/{col_a}", headers=member_h)
        check(f"B1-11 member /collections/{{uuid}} 仍 403 (实际 {r.status_code})", r.status_code == 403)

        # 10. 未登录 /my 401
        r = await client.get("/api/v1/collections/my")
        check(f"B1-12 未登录 /my 401 (实际 {r.status_code})", r.status_code == 401)

        # 清理授权行（colB 还剩一条）
        await client.delete(
            f"/api/v1/grants/?user_id={urllib.parse.quote(MEMBER)}&collection_id={col_b}",
            headers=admin_h)


async def run_api(col_a: str, col_b: str, url: str):
    """创建测试库 engine，把 app 和全局 pg_db 重定向到 langchat_test。"""
    engine = create_async_engine(url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        from src.main import app
        async with redirect_app_db(app, maker, url):
            await _run_api_body(col_a, col_b, app)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    col_a, col_b = asyncio.run(setup())
    url = test_db_url()
    try:
        asyncio.run(run_api(col_a, col_b, url))
    finally:
        sync_cleanup(url, col_a, col_b)
    fails = [ok for ok in results if not ok]
    print(f"\n{len(results) - len(fails)}/{len(results)} 通过")
    sys.exit(1 if fails else 0)
