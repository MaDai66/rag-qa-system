# -*- coding: utf-8 -*-
"""B3-B2 文件列表查询隔离测试（API 层，进程内 ASGITransport）。

覆盖：
- member 查询授权库文件 200，且字段不含 cmetadata
- member 查询未授权库 403 同文案（不能通过改 collection_id 跨库）
- member 缺 collection_id -> 400
- member 传不存在 collection_id -> 403 同文案（防枚举）
- admin 不传 collection_id 全量、按库查询，原行为不变
- 上传/删除接口 member 仍 403（只读，不开放写）

虚拟数据 b3b2_ 前缀 + 随机 uuid，结束由 psycopg 同步清理，零残留。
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
from src.models.collection import Collection
from src.models.file import File
from src.models.user import User

MEMBER = "b3b2_member"
PW = "b3b2_pw"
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
    try:
        async with maker() as db:
            record = await DataDictionaryService(db).get_by_key(auth_config.AUTH_SECRET_KEY)
            assert record is not None and record.value, "data_dictionary 无 auth_secret"
            auth_config._secret = record.value.encode("utf-8")

            now = datetime.now(timezone.utc)
            db.add_all([
                User(id=MEMBER, name="b3b2测试会员", username=MEMBER,
                     password_hash=hash_password(PW), role="member", status=1, create_time=now),
                Collection(uuid=col_a, name="b3b2_库A", create_time=now),
                Collection(uuid=col_b, name="b3b2_库B", create_time=now),
                File(uuid=file_a, file_name="b3b2_a.txt", file_extension="txt",
                     cmetadata={"internal": "x"}, collection_id=col_a, create_time=now),
                File(uuid=file_b, file_name="b3b2_b.txt", file_extension="txt",
                     cmetadata={"internal": "y"}, collection_id=col_b, create_time=now),
            ])
            await db.commit()
    finally:
        await engine.dispose()
    return str(col_a), str(col_b), str(file_a), str(file_b)


def sync_cleanup(url: str, ids: list):
    import psycopg
    parsed = urllib.parse.urlparse(url)
    conn_str = (f"user={parsed.username} password={parsed.password} "
                f"host={parsed.hostname} port={parsed.port} dbname={parsed.path.lstrip('/')}")
    col_a, col_b, file_a, file_b = ids
    with psycopg.connect(conn_str, autocommit=True) as conn:
        conn.execute("DELETE FROM user_collection WHERE user_id = %s", (MEMBER,))
        conn.execute("DELETE FROM file WHERE uuid IN (%s, %s)", (file_a, file_b))
        conn.execute("DELETE FROM collection WHERE uuid IN (%s, %s)", (col_a, col_b))
        conn.execute('DELETE FROM "user" WHERE id = %s', (MEMBER,))
        left = conn.execute(
            'SELECT (SELECT count(*) FROM user_collection WHERE user_id = %s)'
            ' + (SELECT count(*) FROM file WHERE uuid IN (%s, %s))'
            ' + (SELECT count(*) FROM collection WHERE uuid IN (%s, %s))'
            ' + (SELECT count(*) FROM "user" WHERE id = %s)',
            (MEMBER, file_a, file_b, col_a, col_b, MEMBER),
        ).fetchone()[0]
        check("清理后虚拟数据归零", left == 0)


async def _run_api_body(col_a, col_b, file_a, file_b, app):
    import httpx
    from src.core.security import create_token

    member_h = {"Authorization": f"Bearer {create_token(MEMBER, 'b3b2', 'member')}"}
    admin_h = {"Authorization": f"Bearer {create_token('4f6044d0-68c2-4058-97c2-c92360a1647c', 'b3b2', 'admin')}"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 授权 colA
        r = await client.post("/api/v1/grants/", headers=admin_h, json={
            "user_id": MEMBER, "collection_id": col_a, "permission": "read"})
        check(f"F1 授权 colA 成功 (实际 {r.status_code})", r.status_code == 200)

        # member 查询授权库文件
        r = await client.get(f"/api/v1/files/?collection_id={col_a}", headers=member_h)
        rows = (r.json().get("data") or []) if r.status_code == 200 else None
        uuids = {row["uuid"] for row in rows} if rows else set()
        no_meta = all("cmetadata" not in row and "path" not in str(row.keys()).lower()
                      for row in rows) if rows else False
        check("F2 member 授权库文件列表 200 且只含 colA 文件", r.status_code == 200 and uuids == {file_a})
        check("F3 member 文件列表不含 cmetadata/路径字段", no_meta)

        # member 未授权库 -> 403 同文案
        r = await client.get(f"/api/v1/files/?collection_id={col_b}", headers=member_h)
        d = r.json()
        check("F4 member 未授权库文件列表 403 同文案",
              r.status_code == 403 and d.get("message") == "无权访问该知识库")

        # member 缺 collection_id -> 400
        r = await client.get("/api/v1/files/", headers=member_h)
        check(f"F5 member 缺 collection_id 400 (实际 {r.status_code})", r.status_code == 400)

        # member 不存在 collection_id -> 403 同文案（防枚举）
        r = await client.get(f"/api/v1/files/?collection_id={uuid4()}", headers=member_h)
        d = r.json()
        check("F6 member 不存在库 403 同文案",
              r.status_code == 403 and d.get("message") == "无权访问该知识库")

        # member 非法 uuid -> 业务错误（HTTP200 + code400，与 chat.py 口径一致）
        r = await client.get("/api/v1/files/?collection_id=not-a-uuid", headers=member_h)
        check("F7 member 非法 collection_id -> HTTP200/code400",
              r.status_code == 200 and r.json().get("code") == 400)

        # admin 不传 collection_id -> 全量（含两个虚拟文件）
        r = await client.get("/api/v1/files/", headers=admin_h)
        rows = (r.json().get("data") or []) if r.status_code == 200 else None
        admin_uuids = {row["uuid"] for row in rows} if rows else set()
        check("F8 admin 不传参全量文件（含 file_a/file_b）",
              r.status_code == 200 and {file_a, file_b} <= admin_uuids)

        # admin 按 collection_id 查询（原行为）
        r = await client.get(f"/api/v1/files/?collection_id={col_a}", headers=admin_h)
        rows = (r.json().get("data") or []) if r.status_code == 200 else None
        uuids = {row["uuid"] for row in rows} if rows else set()
        check("F9 admin 按库查询只含 colA 文件", r.status_code == 200 and uuids == {file_a})

        # member 上传/删除仍 403（只开放只读）
        r = await client.post("/api/v1/files/", headers=member_h)
        check(f"F10 member POST /files/ 仍 403 (实际 {r.status_code})", r.status_code == 403)
        r = await client.delete(f"/api/v1/files/?file_id={file_a}", headers=member_h)
        check(f"F11 member DELETE /files/ 仍 403 (实际 {r.status_code})", r.status_code == 403)

        # 撤权后文件列表立即 403（实时性）
        await client.delete(
            f"/api/v1/grants/?user_id={urllib.parse.quote(MEMBER)}&collection_id={col_a}",
            headers=admin_h)
        r = await client.get(f"/api/v1/files/?collection_id={col_a}", headers=member_h)
        check("F12 撤权后同 token 文件列表立即 403",
              r.status_code == 403 and r.json().get("message") == "无权访问该知识库")


async def run_api(col_a, col_b, file_a, file_b, url):
    """创建测试库 engine，把 app 和全局 pg_db 重定向到 langchat_test。"""
    engine = create_async_engine(url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        from src.main import app
        async with redirect_app_db(app, maker, url):
            await _run_api_body(col_a, col_b, file_a, file_b, app)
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
