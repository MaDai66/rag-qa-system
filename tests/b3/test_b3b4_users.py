# -*- coding: utf-8 -*-
"""B3-B4 用户接口权限收紧测试（API 层，进程内 ASGITransport）。

覆盖：
- member GET /users/ 403；GET /users/{id} 403
- admin GET /users/ 200；GET /users/{id} 200
- 列表/详情字段只有 id/name/role（无 password_hash/username/status）
- member 自身信息走 /auth/me 正常

使用本轮创建的合成管理员和普通账号，退出时清理。
"""
import asyncio
import sys
from pathlib import Path

LANGCHAT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(LANGCHAT))

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.db_config import test_db_url
from tests.db_isolation import redirect_app_db
from tests.s4.synthetic_fixtures import synthetic_fixtures

results = []


def check(name, cond):
    results.append(bool(cond))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")


async def _run_api_body(admin_id, member_id, app):
    import httpx
    from src.core.security import create_token

    admin_h = {"Authorization": f"Bearer {create_token(admin_id, 'b3b4', 'admin')}"}
    member_h = {"Authorization": f"Bearer {create_token(member_id, 'b3b4', 'member')}"}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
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


async def run_api(url):
    """创建测试库 engine，把 app 和全局 pg_db 重定向到 langchat_test。"""
    engine = create_async_engine(url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        from src.main import app
        async with synthetic_fixtures(maker) as fx, redirect_app_db(app, maker, url):
            await _run_api_body(fx.admin, fx.member, app)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    url = test_db_url()
    asyncio.run(run_api(url))
    fails = [ok for ok in results if not ok]
    print(f"\n{len(results) - len(fails)}/{len(results)} 通过")
    sys.exit(1 if fails else 0)
