# -*- coding: utf-8 -*-
"""S11 RBAC 专项测试：权限矩阵、跨学生、撤权即时生效、403 优先于 503。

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
TEST_REASON = f"s4-rbac-cleanup-{uuid.uuid4().hex}"


def check(name, cond, extra=""):
    results.append(bool(cond))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}{(' ' + extra) if extra else ''}")


async def main():
    import httpx
    from src.core.security import create_token
    from src.core.score_algo_guard import STATUS
    from src.main import app

    url = test_db_url()
    engine = create_async_engine(url)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    results.clear()
    old_status = dict(STATUS)
    try:
        async with synthetic_fixtures(maker, scores=True) as fx:
            admin_id, member_id = fx.admin, fx.member
            self_sid, other_sid = fx.student, fx.other_student
            async with maker() as db:
                admin_perm_count = (await db.execute(text(
                    "SELECT count(*) FROM score_user_permissions WHERE user_id = :u"
                ), {"u": admin_id})).scalar_one()
            admin_h = {"Authorization": f"Bearer {create_token(admin_id, 's4rbac', 'admin')}"}
            member_h = {"Authorization": f"Bearer {create_token(member_id, 's4rbac', 'member')}"}
            grant_url = f"/api/v1/scores/permissions/users/{member_id}/grant"
            revoke_url = f"/api/v1/scores/permissions/users/{member_id}/revoke"
            async with redirect_app_db(app, maker, url):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport,
                                              base_url="http://testserver") as c:
                    check("R1 admin 没有任何权限行", admin_perm_count == 0,
                          f"(实际 {admin_perm_count})")
                    r = await c.get(f"/api/v1/scores/student/{self_sid}", headers=admin_h)
                    check(f"R2 admin 无权限行仍可查成绩 (实际 {r.status_code})",
                          r.status_code == 200)
                    r = await c.get(f"/api/v1/scores/student/{self_sid}", headers=member_h)
                    check(f"R3 member 无权限 403 (实际 {r.status_code})", r.status_code == 403)

                    r = await c.post(grant_url, headers=admin_h,
                                     json={"permission": "score:personal", "reason": TEST_REASON})
                    check(f"R4 授予 score:personal 200 (实际 {r.status_code})", r.status_code == 200)
                    r = await c.get(f"/api/v1/scores/student/{self_sid}", headers=member_h)
                    check(f"R5 本人有端点权限 200 (实际 {r.status_code})", r.status_code == 200)

                    r = await c.post(revoke_url, headers=admin_h,
                                     json={"permission": "score:personal", "reason": TEST_REASON})
                    check(f"R6 撤销 score:personal 200 (实际 {r.status_code})", r.status_code == 200)
                    r = await c.get(f"/api/v1/scores/student/{self_sid}", headers=member_h)
                    check(f"R7 撤权后立即 403 (实际 {r.status_code})", r.status_code == 403)

                    r = await c.post(grant_url, headers=admin_h,
                                     json={"permission": "score:stats", "reason": TEST_REASON})
                    check(f"R8 授予非本端点权限 200 (实际 {r.status_code})", r.status_code == 200)
                    r = await c.get(f"/api/v1/scores/student/{self_sid}", headers=member_h)
                    check(f"R9 只有其他端点权限仍 403 (实际 {r.status_code})", r.status_code == 403)

                    r = await c.post(grant_url, headers=admin_h,
                                     json={"permission": "score:personal", "reason": TEST_REASON})
                    check(f"R10 重新授予 score:personal (实际 {r.status_code})", r.status_code == 200)
                    r = await c.get(f"/api/v1/scores/student/{other_sid}", headers=member_h)
                    check(f"R11 无 cross_student 查他人 403 (实际 {r.status_code})",
                          r.status_code == 403)

                    r = await c.post(grant_url, headers=admin_h,
                                     json={"permission": "score:cross_student", "reason": TEST_REASON})
                    check(f"R12 授予 cross_student (实际 {r.status_code})", r.status_code == 200)
                    r = await c.get(f"/api/v1/scores/student/{other_sid}", headers=member_h)
                    check(f"R13 端点权限+cross 查他人 200 (实际 {r.status_code})",
                          r.status_code == 200)

                    r = await c.post(revoke_url, headers=admin_h,
                                     json={"permission": "score:personal", "reason": TEST_REASON})
                    check(f"R14 撤销端点权限 (实际 {r.status_code})", r.status_code == 200)
                    r = await c.get(f"/api/v1/scores/student/{other_sid}", headers=member_h)
                    check(f"R15 只有 cross、缺少端点权限仍 403 (实际 {r.status_code})",
                          r.status_code == 403)

                    # 403 权限错误优先于 Guard 503
                    r = await c.post(grant_url, headers=admin_h,
                                     json={"permission": "score:gpa_trend", "reason": TEST_REASON})
                    check(f"R16 授予 gpa_trend (实际 {r.status_code})", r.status_code == 200)
                    STATUS["ok"] = False
                    STATUS["reason"] = "rbac-order-test"
                    STATUS["checked_at"] = None
                    r = await c.get(f"/api/v1/scores/student/{self_sid}/gpa-trend",
                                    headers=member_h)
                    check(f"R17 有权限+算法失败 503 (实际 {r.status_code})", r.status_code == 503)
                    r = await c.post(revoke_url, headers=admin_h,
                                     json={"permission": "score:gpa_trend", "reason": TEST_REASON})
                    check(f"R18 撤销 gpa_trend (实际 {r.status_code})", r.status_code == 200)
                    r = await c.get(f"/api/v1/scores/student/{self_sid}/gpa-trend",
                                    headers=member_h)
                    check(f"R19 无权限+算法失败仍 403 (权限优先) (实际 {r.status_code})",
                          r.status_code == 403)
    finally:
        STATUS.clear()
        STATUS.update(old_status)
        await engine.dispose()

    fails = [x for x in results if not x]
    print(f"\n{len(results) - len(fails)}/{len(results)} 通过")
    return 0 if not fails else 1


def test_s4_score_rbac():
    assert asyncio.run(main()) == 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
