# -*- coding: utf-8 -*-
"""S3+S4 API 测试：RBAC 授权、12 个接口、参数校验、掩码、审计。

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
TEST_REASON = f"s4-score-api-cleanup-{uuid.uuid4().hex}"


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

    from src.core.score_algo_guard import STATUS, verify_score_algo

    results.clear()
    old_status = dict(STATUS)
    try:
        async with synthetic_fixtures(maker, scores=True) as fx:
            admin_id, member_id = fx.admin, fx.member
            sid, code, MAJOR, GRADE = fx.student, fx.semester, fx.major, "2099"
            async with maker() as db:
                algo = await verify_score_algo(db)
                assert algo["ok"] is True, f"算法版本校验未通过：{algo['reason']}"

            admin_h = {"Authorization": f"Bearer {create_token(admin_id, 's4', 'admin')}"}
            member_h = {"Authorization": f"Bearer {create_token(member_id, 's4', 'member')}"}
            async with redirect_app_db(app, maker, url):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
                    # ---------- 认证/授权 ----------
                    r = await c.get("/api/v1/scores/semesters")
                    check(f"T1 未登录 401 (实际 {r.status_code})", r.status_code == 401)
                    r = await c.get(f"/api/v1/scores/student/{sid}", headers=member_h)
                    check(f"T2 未授权 member 403 (实际 {r.status_code})", r.status_code == 403)
                    r = await c.get(f"/api/v1/scores/student/{sid}", headers=admin_h)
                    check(f"T3 admin 直接可查 200 (实际 {r.status_code})", r.status_code == 200)
                    r = await c.post("/api/v1/scores/access", headers=member_h, json={"user_id": member_id})
                    check(f"T4 member 自己调用旧授权接口 403 (实际 {r.status_code})", r.status_code == 403)

                    # ---------- 新 RBAC：grant / 幂等 / 本人查询 ----------
                    grant_url = f"/api/v1/scores/permissions/users/{member_id}/grant"
                    revoke_url = f"/api/v1/scores/permissions/users/{member_id}/revoke"
                    r = await c.post(grant_url, headers=admin_h, json={"permission": "score:personal", "reason": TEST_REASON})
                    ok = r.status_code == 200 and (r.json().get("data") or {}).get("result") == "created"
                    check(f"T5 admin 授予 score:personal 200 created (实际 {r.status_code})", ok)
                    r = await c.get(f"/api/v1/scores/student/{sid}", headers=member_h)
                    check(f"T6 已授权 member 本人查询 200 (实际 {r.status_code})", r.status_code == 200)
                    r = await c.post(grant_url, headers=admin_h, json={"permission": "score:personal", "reason": TEST_REASON})
                    check("T7 重复授予幂等 already_granted",
                          r.status_code == 200 and (r.json().get("data") or {}).get("result") == "already_granted")
                    r = await c.post(grant_url, headers=admin_h, json={"permission": "score:evil", "reason": TEST_REASON})
                    check(f"T8 非法权限码 400 (实际 {r.status_code})", r.status_code == 400)
                    r = await c.post("/api/v1/scores/permissions/users/no_such_user/grant",
                                     headers=admin_h, json={"permission": "score:personal", "reason": TEST_REASON})
                    check(f"T9 不存在用户 404 (实际 {r.status_code})", r.status_code == 404)

                    # ---------- 九个查询接口 ----------
                    r = await c.get("/api/v1/scores/semesters", headers=admin_h)
                    rows = (r.json().get("data") or [])
                    check("Q1 学期列表包含本次合成学期",
                          r.status_code == 200 and any(row["semester_code"] == code for row in rows))
                    r = await c.get(f"/api/v1/scores/student/{sid}", headers=admin_h)
                    d = r.json().get("data") or {}
                    check("Q2 学生档案含 student+records",
                          r.status_code == 200 and "student" in d and isinstance(d.get("records"), list))
                    r = await c.get(f"/api/v1/scores/student/{sid}/semester/{code}", headers=admin_h)
                    check(f"Q3 指定学期成绩 200 (实际 {r.status_code})", r.status_code == 200)
                    r = await c.get(f"/api/v1/scores/student/{sid}/gpa-trend", headers=admin_h)
                    check(f"Q4 GPA 趋势 200 (实际 {r.status_code})", r.status_code == 200)
                    r = await c.get(f"/api/v1/scores/student/{sid}/ranking-trend", headers=admin_h)
                    d = (r.json().get("data") or [])
                    has_both = d and ("rank_raw" in d[0] and "calc_rank" in d[0])
                    check("Q5 排名趋势含 rank_raw 与 calc_rank（两者不覆盖）",
                          r.status_code == 200 and bool(has_both))
                    r = await c.get(f"/api/v1/scores/student/{sid}/scholarships", headers=admin_h)
                    check(f"Q6 奖学金 200 (实际 {r.status_code})", r.status_code == 200)
                    r = await c.get(f"/api/v1/scores/student/{sid}/metrics?metrics=total_score,gpa",
                                    headers=admin_h)
                    check(f"Q7 分项指标 200 (实际 {r.status_code})", r.status_code == 200)
                    r = await c.get(f"/api/v1/scores/rankings?semester={code}&metric=total&major={MAJOR}&grade={GRADE}&limit=5",
                                    headers=admin_h)
                    d = r.json().get("data") or {}
                    items = d.get("items") or []
                    masked = all("*" in (it.get("student_name") or "") for it in items) if items else False
                    check(f"Q8 综合排名 200 且姓名掩码 (n={len(items)})", r.status_code == 200 and masked)
                    r = await c.get(f"/api/v1/scores/rankings?semester={code}&metric=gpa&major={MAJOR}&grade={GRADE}&limit=5",
                                    headers=admin_h)
                    d = r.json().get("data") or {}
                    check("Q9 GPA 排名 200 且无 NULL",
                          r.status_code == 200 and all(it.get("gpa") is not None for it in d.get("items", [])))
                    r = await c.get(f"/api/v1/scores/stats?semester={code}&field=total_score&major={MAJOR}&grade={GRADE}",
                                    headers=admin_h)
                    d = r.json().get("data") or {}
                    check(f"Q10 统计 200 含 n/avg/p50 (实际 {r.status_code})",
                          r.status_code == 200 and d.get("n", 0) > 0)

                    # ---------- 参数校验 ----------
                    r = await c.get("/api/v1/scores/student/NO_SUCH_ID", headers=admin_h)
                    check(f"E1 不存在学号 404 (实际 {r.status_code})", r.status_code == 404)
                    r = await c.get("/api/v1/scores/student/NO_SUCH_ID/semester/1999-2000-1", headers=admin_h)
                    check(f"E2 不存在学期 404 (实际 {r.status_code})", r.status_code == 404)
                    r = await c.get(f"/api/v1/scores/rankings?semester=1999-2000-1", headers=admin_h)
                    check(f"E3 排名不存在学期 404 (实际 {r.status_code})", r.status_code == 404)
                    r = await c.get(f"/api/v1/scores/student/{sid}/metrics?metrics=evil_col", headers=admin_h)
                    check(f"E4 非白名单指标 400 (实际 {r.status_code})", r.status_code == 400)
                    r = await c.get(f"/api/v1/scores/stats?semester={code}&field=evil_col", headers=admin_h)
                    check(f"E5 非白名单统计字段 400 (实际 {r.status_code})", r.status_code == 400)
                    r = await c.get(f"/api/v1/scores/rankings?semester={code}&metric=evil", headers=admin_h)
                    check(f"E6 非法 metric 400 (实际 {r.status_code})", r.status_code == 400)
                    r = await c.get(f"/api/v1/scores/rankings?semester={code}&limit=999", headers=admin_h)
                    check(f"E7 limit 超上限 422 (实际 {r.status_code})", r.status_code == 422)

                    # ---------- 撤销 ----------
                    r = await c.post(revoke_url, headers=admin_h, json={"permission": "score:personal", "reason": TEST_REASON})
                    check("T10 撤销 200 revoked=true",
                          r.status_code == 200 and (r.json().get("data") or {}).get("revoked") is True)
                    r = await c.get(f"/api/v1/scores/student/{sid}", headers=member_h)
                    check(f"T11 撤权后同 token 立即 403 (实际 {r.status_code})", r.status_code == 403)
                    r = await c.post(revoke_url, headers=admin_h, json={"permission": "score:personal", "reason": TEST_REASON})
                    check("T12 重复撤销 revoked=false",
                          r.status_code == 200 and (r.json().get("data") or {}).get("revoked") is False)

            # ---------- 审计与数据完整性 ----------
            async with maker() as db:
                n_audit = (await db.execute(text(
                    "SELECT count(*) FROM score_permission_audit WHERE reason = :r"),
                    {"r": TEST_REASON})).scalar_one()
                check(f"A1 新 RBAC 审计仅记录实际变更 (实际 {n_audit} 条)", n_audit == 2)
                left = (await db.execute(text(
                    "SELECT count(*) FROM score_user_permissions WHERE user_id = :u"),
                    {"u": member_id})).scalar_one()
                check("A2 测试后 member 无 score:personal 残留", left == 0)
                counts = (await db.execute(text(
                    "SELECT count(*) AS total, count(*) FILTER (WHERE version_status='approved') AS approved "
                    "FROM score_records WHERE student_id IN (:first, :second)"
                ), {"first": sid, "second": fx.other_student})).mappings().one()
                check("A3 合成成绩记录保持两条", counts["total"] == 2)
                check("A4 合成成绩仍为正式版本", counts["approved"] == 2)

    finally:
        STATUS.clear()
        STATUS.update(old_status)
        await engine.dispose()

    fails = [x for x in results if not x]
    print(f"\n{len(results) - len(fails)}/{len(results)} 通过")
    return 0 if not fails else 1


def test_s4_score_api():
    assert asyncio.run(main()) == 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
