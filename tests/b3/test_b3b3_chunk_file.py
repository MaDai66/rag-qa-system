# -*- coding: utf-8 -*-
"""B3-B3 Chunk 文件切分列表查询隔离测试（API 层，进程内 ASGITransport）。

覆盖：
- member 查询授权库文件的 chunk 列表 200 且只含该文件 chunk
- member 查询未授权文件的 chunk 列表 403 同文案（改 file_id 不能跨库）
- 伪造 file_id（不存在）403 同文案；非法格式 403 同文案
- admin 原行为不变（授权文件 200；不存在的文件返回空列表而非 403）
- B2-B 引用接口 chunk/{uuid} 授权逻辑不破坏
- 撤权后切分列表立即 403

虚拟数据 b3b3_ 前缀 + 随机 uuid，结束由 psycopg 同步清理，零残留。
"""
import asyncio
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

LANGCHAT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(LANGCHAT))

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.db_config import test_db_url
from tests.db_isolation import redirect_app_db
from src.core.security import hash_password
from src.models.chunk import Chunk
from src.models.collection import Collection
from src.models.file import File
from src.models.user import User

MEMBER = "b3b3_member"
PW = "b3b3_pw"
results = []


def check(name, cond):
    results.append(bool(cond))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")


async def setup():
    import src.core.auth_config as auth_config
    from src.services.data_dictionary_service import DataDictionaryService

    url = test_db_url()
    engine = create_async_engine(url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    col_a, col_b = uuid4(), uuid4()
    file_a, file_b = uuid4(), uuid4()
    ch_a1, ch_a2, ch_b1 = uuid4(), uuid4(), uuid4()
    try:
        async with maker() as db:
            record = await DataDictionaryService(db).get_by_key(auth_config.AUTH_SECRET_KEY)
            assert record is not None and record.value, "data_dictionary 无 auth_secret"
            auth_config._secret = record.value.encode("utf-8")

            now = datetime.now(timezone.utc)
            db.add_all([
                User(id=MEMBER, name="b3b3测试会员", username=MEMBER,
                     password_hash=hash_password(PW), role="member", status=1, create_time=now),
                Collection(uuid=col_a, name="b3b3_库A", create_time=now),
                Collection(uuid=col_b, name="b3b3_库B", create_time=now),
                File(uuid=file_a, file_name="b3b3_a.txt", file_extension="txt",
                     collection_id=col_a, create_time=now),
                File(uuid=file_b, file_name="b3b3_b.txt", file_extension="txt",
                     collection_id=col_b, create_time=now),
                Chunk(uuid=ch_a1, file_id=file_a, file_name="b3b3_a.txt",
                      context="b3b3_A1正文", index=0, status=1, create_time=now),
                Chunk(uuid=ch_a2, file_id=file_a, file_name="b3b3_a.txt",
                      context="b3b3_A2正文", index=1, status=1, create_time=now),
                Chunk(uuid=ch_b1, file_id=file_b, file_name="b3b3_b.txt",
                      context="b3b3_B1正文", index=0, status=1, create_time=now),
            ])
            await db.commit()
    finally:
        await engine.dispose()
    return str(col_a), str(col_b), str(file_a), str(file_b), str(ch_a1), str(ch_a2), str(ch_b1)


def sync_cleanup(url: str, ids: list):
    import psycopg
    parsed = urllib.parse.urlparse(url)
    conn_str = (f"user={parsed.username} password={parsed.password} "
                f"host={parsed.hostname} port={parsed.port} dbname={parsed.path.lstrip('/')}")
    col_a, col_b, file_a, file_b, ch_a1, ch_a2, ch_b1 = ids
    with psycopg.connect(conn_str, autocommit=True) as conn:
        conn.execute("DELETE FROM user_collection WHERE user_id = %s", (MEMBER,))
        conn.execute("DELETE FROM chunk WHERE uuid IN (%s, %s, %s)", (ch_a1, ch_a2, ch_b1))
        conn.execute("DELETE FROM file WHERE uuid IN (%s, %s)", (file_a, file_b))
        conn.execute("DELETE FROM collection WHERE uuid IN (%s, %s)", (col_a, col_b))
        conn.execute('DELETE FROM "user" WHERE id = %s', (MEMBER,))
        left = conn.execute(
            'SELECT (SELECT count(*) FROM user_collection WHERE user_id = %s)'
            ' + (SELECT count(*) FROM chunk WHERE uuid IN (%s, %s, %s))'
            ' + (SELECT count(*) FROM file WHERE uuid IN (%s, %s))'
            ' + (SELECT count(*) FROM collection WHERE uuid IN (%s, %s))'
            ' + (SELECT count(*) FROM "user" WHERE id = %s)',
            (MEMBER, ch_a1, ch_a2, ch_b1, file_a, file_b, col_a, col_b, MEMBER),
        ).fetchone()[0]
        check("清理后虚拟数据归零", left == 0)


async def _run_api_body(col_a, col_b, file_a, file_b, ch_a1, ch_a2, ch_b1, app):
    import httpx
    from src.core.security import create_token

    member_h = {"Authorization": f"Bearer {create_token(MEMBER, 'b3b3', 'member')}"}
    admin_h = {"Authorization": f"Bearer {create_token('4f6044d0-68c2-4058-97c2-c92360a1647c', 'b3b3', 'admin')}"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        r = await client.post("/api/v1/grants/", headers=admin_h, json={
            "user_id": MEMBER, "collection_id": col_a, "permission": "read"})
        check(f"C1 授权 colA 成功 (实际 {r.status_code})", r.status_code == 200)

        # member 授权文件切分列表
        r = await client.get(f"/api/v1/chunks/file/{file_a}", headers=member_h)
        rows = (r.json().get("data") or []) if r.status_code == 200 else None
        uuids = {row["uuid"] for row in rows} if rows else set()
        check("C2 member 授权文件 chunk 列表 200 且只含该文件 chunk",
              r.status_code == 200 and uuids == {ch_a1, ch_a2})

        # member 未授权文件 -> 403 同文案
        r = await client.get(f"/api/v1/chunks/file/{file_b}", headers=member_h)
        d = r.json()
        check("C3 member 未授权文件 chunk 列表 403 同文案",
              r.status_code == 403 and d.get("message") == "无权访问该知识库")

        # 伪造 file_id（不存在）-> 403 同文案
        r = await client.get(f"/api/v1/chunks/file/{uuid4()}", headers=member_h)
        d = r.json()
        check("C4 member 伪造 file_id 403 同文案",
              r.status_code == 403 and d.get("message") == "无权访问该知识库")

        # 非法格式 -> 403 同文案
        r = await client.get("/api/v1/chunks/file/not-a-uuid", headers=member_h)
        d = r.json()
        check("C5 member 非法 file_id 403 同文案",
              r.status_code == 403 and d.get("message") == "无权访问该知识库")

        # admin 原行为：授权文件 200；不存在文件返回空列表（非 403）
        r = await client.get(f"/api/v1/chunks/file/{file_a}", headers=admin_h)
        rows = (r.json().get("data") or []) if r.status_code == 200 else None
        uuids = {row["uuid"] for row in rows} if rows else set()
        check("C6 admin 授权文件 chunk 列表 200 原行为不变",
              r.status_code == 200 and uuids == {ch_a1, ch_a2})
        r = await client.get(f"/api/v1/chunks/file/{uuid4()}", headers=admin_h)
        check("C7 admin 不存在文件返回空列表 200（原行为）",
              r.status_code == 200 and (r.json().get("data") == []))

        # B2-B 引用接口不破坏：member 授权库 chunk 200、未授权库 chunk 403
        r = await client.get(f"/api/v1/chunks/chunk/{ch_a1}", headers=member_h)
        check(f"C8 member 授权库 chunk 引用 200 (实际 {r.status_code})", r.status_code == 200)
        r = await client.get(f"/api/v1/chunks/chunk/{ch_b1}", headers=member_h)
        d = r.json()
        check("C9 member 未授权库 chunk 引用 403 同文案",
              r.status_code == 403 and d.get("message") == "无权访问该知识库")

        # 撤权后切分列表立即 403
        await client.delete(
            f"/api/v1/grants/?user_id={urllib.parse.quote(MEMBER)}&collection_id={col_a}",
            headers=admin_h)
        r = await client.get(f"/api/v1/chunks/file/{file_a}", headers=member_h)
        check("C10 撤权后同 token 切分列表立即 403",
              r.status_code == 403 and r.json().get("message") == "无权访问该知识库")


async def run_api(col_a, col_b, file_a, file_b, ch_a1, ch_a2, ch_b1, url):
    """创建测试库 engine，把 app 和全局 pg_db 重定向到 langchat_test。"""
    engine = create_async_engine(url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        from src.main import app
        async with redirect_app_db(app, maker, url):
            await _run_api_body(col_a, col_b, file_a, file_b, ch_a1, ch_a2, ch_b1, app)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    ids = asyncio.run(setup())
    url = test_db_url()
    try:
        asyncio.run(run_api(*ids, url=url))
    finally:
        sync_cleanup(url, ids)
    fails = [ok for ok in results if not ok]
    print(f"\n{len(results) - len(fails)}/{len(results)} 通过")
    sys.exit(1 if fails else 0)
