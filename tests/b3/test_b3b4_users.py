# -*- coding: utf-8 -*-
"""B3-B4 用户接口权限收紧测试（API 层，进程内 ASGITransport）。

覆盖：
- member GET /users/ 403；GET /users/{id} 403
- admin GET /users/ 200；GET /users/{id} 200
- 列表/详情字段只有 id/name/role（无 password_hash/username/status）
- member 自身信息走 /auth/me 正常

用真实 admin/member 账号（只读，不创建虚拟数据，无清理需求）。
"""
import asyncio
import sys
from pathlib import Path

LANGCHAT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(LANGCHAT))

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from src.config.loader import load_yaml_config
from src.models.user import User

results = []


def check(name, cond):
    results.append(bool(cond))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")


async def setup():
    import src.core.auth_config as auth_config
    from src.services.data_dictionary_service import DataDictionaryService

    conf = load_yaml_config(str(LANGCHAT / "conf.yaml"))
    url = conf["db"]["url"]
    engine = create_async_engine(url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as db:
            record = await DataDictionaryService(db).get_by_key(auth_config.AUTH_SECRET_KEY)
            assert record is not None and record.value, "data_dictionary 无 auth_secret"
            auth_config._secret = record.value.encode("utf-8")
            admin_id = (await db.execute(
                select(User.id).where(User.role == "admin"))).scalar_one_or_none()
            member_id = (await db.execute(
                select(User.id).where(User.role == "member"))).scalar_one_or_none()
            assert admin_id and member_id, "缺少 admin/member 账号"
    finally:
        await engine.dispose()
    return admin_id, member_id


async def run_api(admin_id, member_id):
    import httpx2
    from src.core.security import create_token
    from src.main import app

    admin_h = {"Authorization": f"Bearer {create_token(admin_id, 'b3b4', 'admin')}"}
    member_h = {"Authorization": f"Bearer {create_token(member_id, 'b3b4', 'member')}"}

    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:
        r = await client.get("/api/v1/users/", headers=member_h)
        check(f"U1 member GET /users/ 403 (实际 {r.status_code})", r.status_code == 403)

        r = await client.get(f"/api/v1/users/{admin_id}", headers=member_h)
        check(f"U2 member GET /users/{{id}} 403 (实际 {r.status_code})", r.status_code == 403)

        r = await client.get("/api/v1/users/", headers=admin_h)
        rows = (r.json().get("data") or []) if r.status_code == 200 else None
        check("U3 admin GET /users/ 200 且列表非空",
              r.status_code == 200 and rows is not None and len(rows) >= 2)

        field_ok = all(set(row.keys()) == {"id", "name", "role"} for row in rows) if rows else False
        check("U4 用户列表字段只有 id/name/role（无 password_hash）", field_ok)

        r = await client.get(f"/api/v1/users/{member_id}", headers=admin_h)
        row = (r.json().get("data") or {}) if r.status_code == 200 else None
        check("U5 admin GET /users/{id} 200 且字段只有 id/name/role",
              r.status_code == 200 and row is not None and set(row.keys()) == {"id", "name", "role"})

        r = await client.get("/api/v1/auth/me", headers=member_h)
        row = (r.json().get("data") or {}) if r.status_code == 200 else None
        check("U6 member GET /auth/me 200 拿到自身信息",
              r.status_code == 200 and row is not None and row.get("id") == member_id)

        r = await client.get("/api/v1/users/", headers=admin_h)
        rows = (r.json().get("data") or []) if r.status_code == 200 else []
        member_in_list = any(row.get("id") == member_id for row in rows)
        check("U7 admin 列表中仍能看到 member（授权管理需要）", member_in_list)


if __name__ == "__main__":
    admin_id, member_id = asyncio.run(setup())
    asyncio.run(run_api(admin_id, member_id))
    fails = [ok for ok in results if not ok]
    print(f"\n{len(results) - len(fails)}/{len(results)} 通过")
    sys.exit(1 if fails else 0)
