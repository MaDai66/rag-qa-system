# -*- coding: utf-8 -*-
"""专业归一与审核回归，只使用本轮合成映射和成绩。"""
import asyncio
import sys
from pathlib import Path

LANGCHAT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(LANGCHAT))

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.db_config import test_db_url
from tests.s4.synthetic_fixtures import synthetic_fixtures
from src.dao.score_dao import ScoreDAO
from src.services.score_service import ScoreService

results = []


def check(name, cond, extra=""):
    results.append(bool(cond))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}{(' ' + extra) if extra else ''}")


async def main():
    engine = create_async_engine(test_db_url())
    maker = async_sessionmaker(engine, expire_on_commit=False)
    results.clear()
    try:
        async with synthetic_fixtures(maker, scores=True, mapping=True) as fx:
            mid, raw, canonical = fx.mapping_id, fx.major, f"{fx.major}_canonical"
            async with maker() as db:
                dao = ScoreDAO(db)
                sem = await dao.get_semester(fx.semester)
                sem_id = sem["id"]

                async def rank(major, grade="2099"):
                    return await dao.ranking(sem_id, "total", major, grade, 10, 0)

                pending = await rank(raw)
                check("M1 pending 映射使用原专业", len(pending) == 2
                      and all(r["effective_major"] == raw for r in pending))
                await db.execute(text(
                    "UPDATE score_major_mappings SET status='approved' WHERE id=:id"
                ), {"id": mid})
                approved = await rank(canonical)
                check("M2 approved 映射使用标准专业", len(approved) == 2
                      and all(r["effective_major"] == canonical for r in approved))
                check("M3 原始专业保持不变", all(r["major_snapshot"] == raw for r in approved))
                check("M4 过滤走标准专业", not await rank(raw))
                check("M5 JOIN 不重复", len({r["student_id"] for r in approved}) == 2)
                check("M6 年级分区隔离", not await rank(canonical, "2098"))
                await db.rollback()
                check("M7 回滚后映射仍为 pending", (await dao.get_mapping(mid))["status"] == "pending")
                await db.execute(text(
                    "UPDATE score_major_mappings SET status='rejected' WHERE id=:id"
                ), {"id": mid})
                rejected = await rank(raw)
                check("M8 rejected 映射回退原专业", len(rejected) == 2
                      and all(r["effective_major"] == raw for r in rejected))
                await db.rollback()

                # 冲突：expected_status 与实际不符
                res = await dao.review_mapping(mid, "approved", None, "test_admin", "approved", None)
                check("M9 expected_status 不匹配 -> conflict", res["result"] == "conflict")

                # 正常审核
                res = await dao.review_mapping(mid, "approved", canonical, "test_admin",
                                               "pending", "依据：测试")
                check("M10 pending->approved 成功且返回新旧值",
                      res["result"] == "ok" and res["new_status"] == "approved")
                m = await dao.get_mapping(mid)
                check("M11 reviewed_by/reviewed_at 已写入",
                      m["reviewed_by"] == "test_admin" and m["reviewed_at"] is not None)
                hist = await dao.list_mapping_audit(mid)
                check("M12 审核历史 1 条且含前后状态",
                      len(hist) == 1 and hist[0]["old_status"] == "pending"
                      and hist[0]["new_status"] == "approved")

                # Service 层：已审核不可直接再审核
                svc = ScoreService(db)
                try:
                    await svc.review_mapping(mid, {"status": "rejected", "expected_status": "approved"},
                                             "test_admin")
                    check("M13 已审核映射再次审核被拒", False)
                except ValueError:
                    check("M13 已审核映射再次审核被拒", True)

                # Service：raw == canonical 不能批准（用临时映射改回 pending 验证）
                await db.execute(text(
                    "UPDATE score_major_mappings SET status='pending', canonical_major=raw_major "
                    "WHERE id=:i"), {"i": mid})
                await db.commit()
                try:
                    await svc.review_mapping(mid, {"status": "approved", "expected_status": "pending"},
                                             "test_admin")
                    check("M14 raw==canonical 批准被拒", False)
                except ValueError:
                    check("M14 raw==canonical 批准被拒", True)
                # 空 canonical 被拒
                await db.execute(text(
                    "UPDATE score_major_mappings SET canonical_major='' WHERE id=:i"), {"i": mid})
                await db.commit()
                try:
                    await svc.review_mapping(mid, {"status": "approved", "expected_status": "pending"},
                                             "test_admin")
                    check("M15 空 canonical 批准被拒", False)
                except ValueError:
                    check("M15 空 canonical 批准被拒", True)

        async with maker() as db:
            dao = ScoreDAO(db)
            check("M16 合成映射已清理", await dao.get_mapping(mid) is None)
            check("M17 合成审核历史已清理", not await dao.list_mapping_audit(mid))
            check("M18 合成成绩已清理", not await dao.get_records(fx.student))
    finally:
        await engine.dispose()

    fails = [x for x in results if not x]
    print(f"\n{len(results) - len(fails)}/{len(results)} 通过")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
