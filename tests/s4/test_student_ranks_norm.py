# -*- coding: utf-8 -*-
"""个人排名与列表排名的一致性，使用同届合成学生和专业别名。"""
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
            async with maker() as db:
                dao = ScoreDAO(db)
                sem_id = (await dao.get_semester(fx.semester))["id"]
                alias = f"{fx.major}_alias"
                await db.execute(text(
                    "UPDATE score_major_mappings SET raw_major=:alias, canonical_major=:major, "
                    "status='approved' WHERE id=:id"
                ), {"alias": alias, "major": fx.major, "id": fx.mapping_id})
                await db.execute(text(
                    "UPDATE score_records SET major_snapshot=:alias "
                    "WHERE student_id=:id AND semester_id=:semester"
                ), {"alias": alias, "id": fx.other_student, "semester": sem_id})
                total = await dao.ranking(sem_id, "total", fx.major, "2099", 10)
                gpa = await dao.ranking(sem_id, "gpa", fx.major, "2099", 10)
                a_total, a_gpa = await dao.student_ranks(fx.student)
                b_total, b_gpa = await dao.student_ranks(fx.other_student)
                total_a, total_b = a_total[sem_id], b_total[sem_id]
                gpa_a, gpa_b = a_gpa[sem_id], b_gpa[sem_id]
                total_ranks = {r["student_id"]: r["calc_rank"] for r in total}
                gpa_ranks = {r["student_id"]: r["calc_rank"] for r in gpa}
                check("N1 个人与列表综合排名一致", total_ranks == {
                    fx.student: total_a["calc_rank"], fx.other_student: total_b["calc_rank"]})
                check("N2 个人与列表 GPA 排名一致", gpa_ranks == {
                    fx.student: gpa_a["gpa_rank"], fx.other_student: gpa_b["gpa_rank"]})
                check("N3 混合命名归入同一专业分区", all(
                    r["scope_total"] == 2 for r in (total_a, total_b, gpa_a, gpa_b)))
                check("N4 GPA 名次顺序正确", gpa_a["gpa_rank"] < gpa_b["gpa_rank"])
                check("N5 综合名次顺序正确", total_a["calc_rank"] < total_b["calc_rank"])
                check("N6 合成别名不构成独立分区",
                      not await dao.ranking(sem_id, "total", alias, "2099", 10))
                await db.rollback()
        async with maker() as db:
            dao = ScoreDAO(db)
            check("N7 合成成绩和映射已清理", not await dao.get_records(fx.student)
                  and await dao.get_mapping(fx.mapping_id) is None)
    finally:
        await engine.dispose()

    fails = [x for x in results if not x]
    print(f"\n{len(results) - len(fails)}/{len(results)} 通过")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
