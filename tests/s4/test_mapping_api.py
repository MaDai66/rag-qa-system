# -*- coding: utf-8 -*-
"""S7-A 审核 API 测试：RBAC 元数据权限、状态码、事务与历史。

合成账号和业务数据按用例创建并清理，仅连接 langchat_test。
"""
import asyncio
import sys
import uuid
from pathlib import Path

LANGCHAT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(LANGCHAT))

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.db_config import test_db_url
from tests.db_isolation import redirect_app_db
from tests.s4.synthetic_fixtures import synthetic_fixtures

results = []
TEST_REASON = f"s4-mapping-cleanup-{uuid.uuid4().hex}"


def check(name, cond):
    results.append(bool(cond))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")


async def main():
    import httpx
    from src.core.security import create_token
    from src.main import app

    url = test_db_url()
    engine = create_async_engine(url)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    results.clear()
    try:
        async with synthetic_fixtures(maker, mapping=True) as fx:
            admin_id, member_id, mid = fx.admin, fx.member, fx.mapping_id
            admin_h = {"Authorization": f"Bearer {create_token(admin_id, 's4', 'admin')}"}
            member_h = {"Authorization": f"Bearer {create_token(member_id, 's4', 'member')}"}
            async with redirect_app_db(app, maker, url):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
                    # 权限矩阵
                    r = await c.get("/api/v1/scores/major-mappings")
                    check(f"A1 未登录列表 401 (实际 {r.status_code})", r.status_code == 401)
                    r = await c.get("/api/v1/scores/major-mappings", headers=member_h)
                    check(f"A2 未授权 member 列表 403 (实际 {r.status_code})", r.status_code == 403)
                    r = await c.post(
                        f"/api/v1/scores/permissions/users/{member_id}/grant",
                        headers=admin_h, json={"permission": "score:personal", "reason": TEST_REASON})
                    check(f"A2b admin 授予 score:personal 成功 (实际 {r.status_code})", r.status_code == 200)
                    r = await c.get("/api/v1/scores/major-mappings", headers=member_h)
                    check(f"A2c member 有任一成绩权限后元数据 200 (实际 {r.status_code})",
                          r.status_code == 200)
                    r = await c.get("/api/v1/scores/major-mappings", headers=admin_h)
                    rows = r.json().get("data") or []
                    check("A3 admin 列表包含合成映射",
                          r.status_code == 200 and any(row["id"] == mid for row in rows))
                    r = await c.get("/api/v1/scores/major-mappings?status=pending", headers=admin_h)
                    rows = r.json().get("data") or []
                    check("A4 status 筛选生效",
                          r.status_code == 200 and all(x["status"] == "pending" for x in rows)
                          and any(row["id"] == mid for row in rows))
                    r = await c.get(f"/api/v1/scores/major-mappings/{mid}", headers=admin_h)
                    d = r.json().get("data") or {}
                    check("A5 单条详情含 mapping + audit_history",
                          r.status_code == 200 and "mapping" in d and "audit_history" in d)
                    r = await c.get("/api/v1/scores/major-mappings/999999", headers=admin_h)
                    check(f"A6 不存在映射 404 (实际 {r.status_code})", r.status_code == 404)

                    # 审核
                    r = await c.patch(f"/api/v1/scores/major-mappings/{mid}", headers=member_h,
                                      json={"status": "approved", "expected_status": "pending"})
                    check(f"A7 member 审核 403 (实际 {r.status_code})", r.status_code == 403)
                    r = await c.patch(f"/api/v1/scores/major-mappings/{mid}", headers=admin_h,
                                      json={"status": "evil", "expected_status": "pending"})
                    check(f"A8 非法 status 400 (实际 {r.status_code})", r.status_code == 400)
                    r = await c.patch(f"/api/v1/scores/major-mappings/{mid}", headers=admin_h,
                                      json={"status": "approved", "expected_status": "approved"})
                    check(f"A9 状态冲突 409 (实际 {r.status_code})", r.status_code == 409)
                    r = await c.patch(f"/api/v1/scores/major-mappings/{mid}", headers=admin_h)
                    check(f"A10 缺请求体 422 (实际 {r.status_code})", r.status_code == 422)
                    r = await c.patch(f"/api/v1/scores/major-mappings/{mid}", headers=admin_h,
                                      json={"status": "approved", "expected_status": "pending",
                                            "remark": "依据：API 测试"})
                    ok = r.status_code == 200 and (r.json().get("data") or {}).get("new_status") == "approved"
                    check(f"A11 admin 批准成功 200 (实际 {r.status_code})", ok)
                    r = await c.get(f"/api/v1/scores/major-mappings/{mid}", headers=admin_h)
                    d = r.json().get("data") or {}
                    hist = d.get("audit_history") or []
                    check("A12 审核后历史 1 条且 reviewer 正确",
                          len(hist) == 1 and hist[0]["reviewer_id"] == admin_id)
                    r = await c.patch(f"/api/v1/scores/major-mappings/{mid}", headers=admin_h,
                                      json={"status": "rejected", "expected_status": "approved"})
                    check(f"A13 已审核映射再次审核 400 (实际 {r.status_code})", r.status_code == 400)
                    r = await c.patch("/api/v1/scores/major-mappings/999999", headers=admin_h,
                                      json={"status": "approved", "expected_status": "pending"})
                    check(f"A14 不存在映射 PATCH 404 (实际 {r.status_code})", r.status_code == 404)

        async with maker() as db:
            remaining = (await db.execute(text(
                "SELECT count(*) FROM score_major_mappings WHERE id = :id"
            ), {"id": mid})).scalar_one()
            audit = (await db.execute(text(
                "SELECT count(*) FROM score_major_mapping_audit WHERE mapping_id = :id"
            ), {"id": mid})).scalar_one()
            users = (await db.execute(text(
                'SELECT count(*) FROM "user" WHERE id IN (:admin, :member)'
            ), {"admin": admin_id, "member": member_id})).scalar_one()
            check("A15 合成映射已清理", remaining == 0)
            check("A16 合成审核历史已清理", audit == 0)
            check("A17 合成用户已清理", users == 0)
    finally:
        await engine.dispose()

    fails = [x for x in results if not x]
    print(f"\n{len(results) - len(fails)}/{len(results)} 通过")
    return 0 if not fails else 1


def test_s4_mapping_api():
    assert asyncio.run(main()) == 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
