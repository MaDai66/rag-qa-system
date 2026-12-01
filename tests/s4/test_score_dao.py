# -*- coding: utf-8 -*-
"""成绩 DAO 功能回归，仅查询本轮合成数据或验证空结果。"""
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


def check(name, cond):
    results.append(bool(cond))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")


async def main():
    engine = create_async_engine(test_db_url())
    maker = async_sessionmaker(engine, expire_on_commit=False)
    results.clear()
    try:
        async with synthetic_fixtures(maker, scores=True, mapping=True) as fx:
            async with maker() as db:
                dao = ScoreDAO(db)
                sid = fx.student
                sems = await dao.list_semesters()
                check("S1 学期列表含合成学期", any(s["semester_code"] == fx.semester for s in sems))
                sem = await dao.get_semester(fx.semester)
                check("S2 按 code 查找到合成学期", sem is not None and sem["semester_code"] == fx.semester)

                st = await dao.get_student(sid)
                check("S3 按学号查学生", st is not None and st["student_id"] == sid)
                check("S4 学生不存在返回 None", await dao.get_student("NO_SUCH_ID_999") is None)

                recs = await dao.get_records(sid)
                check(f"S5 学生历史成绩 >=1 条 (实际 {len(recs)})", len(recs) >= 1)
                recs2 = await dao.get_records(sid, fx.semester)
                check("S6 学期过滤生效",
                      len(recs2) == 1 and recs2[0]["semester_code"] == fx.semester)

                # 排名：综合测评
                rk = await dao.ranking(sem["id"], metric="total", major=fx.major, grade="2099", limit=10)
                ranks = [r["calc_rank"] for r in rk]
                check(f"S7 综合排名返回且名次递增 (n={len(rk)})",
                      len(rk) > 0 and ranks == sorted(ranks))
                check("S8 排名第一为 1", rk[0]["calc_rank"] == 1 if rk else False)
                tot = await dao.ranking_total_count(sem["id"], "total", fx.major, "2099")
                check(f"S9 排名总数 >= 返回数 ({tot} >= {len(rk)})", tot >= len(rk))

                await db.execute(text(
                    "UPDATE score_records SET total_score=89, gpa=NULL WHERE student_id=:sid"
                ), {"sid": fx.other_student})
                rk = await dao.ranking(sem["id"], "total", fx.major, "2099", 10)

                # 并列检测（RANK 语义：并列同名次、后续跳号）
                scores = [float(r["total_score"]) for r in rk]
                ok_rank = len(scores) == 2 and scores[0] == scores[1]
                for i in range(len(rk) - 1):
                    if scores[i] == scores[i + 1] and rk[i]["calc_rank"] != rk[i + 1]["calc_rank"]:
                        ok_rank = False
                check("S10 同分并列同名次(RANK)", ok_rank)

                # GPA 排名：NULL 不参与
                gk = await dao.ranking(sem["id"], metric="gpa", major=fx.major, grade="2099", limit=200)
                check(f"S11 GPA 排名无 NULL 记录 (n={len(gk)})",
                      len(gk) > 0 and all(r["gpa"] is not None for r in gk))
                gcnt = await dao.ranking_total_count(sem["id"], "gpa", fx.major, "2099")
                check(f"S12 GPA 排名总数与返回一致 ({gcnt} vs {len(gk)})",
                      gcnt == len(gk) or len(gk) == 200)

                # 年级隔离：2023 级不应出现在 2024 级分区
                rk23 = await dao.ranking(sem["id"], metric="total", major=fx.major, grade="2098", limit=5)
                check("S13 年级/专业隔离",
                      not rk23)

                # 学生排名
                tmap, gmap = await dao.student_ranks(sid)
                check("S14 学生综合名次可算", len(tmap) >= 1)
                check("S15 学生 GPA 名次可算或 GPA 为空",
                      len(gmap) >= 1 or any(r["gpa"] is None for r in recs))

                # 统计
                stt = await dao.stats(sem["id"], "total_score", fx.major, "2099")
                check(f"S16 统计返回 (n={stt['n']})", stt is not None and stt["n"] > 0)
                try:
                    await dao.stats(sem["id"], "evil_column")
                    check("S17 非白名单字段被拒", False)
                except ValueError:
                    check("S17 非白名单字段被拒", True)

                maps = await dao.list_major_mappings()
                check("S18 映射列表含合成映射", any(m["id"] == fx.mapping_id for m in maps))
                check("S19 pending 不进入批准映射", fx.major not in await dao.approved_major_map())
                check("S20 合成用户无旧版授权", not await dao.has_score_access(fx.member))
        async with maker() as db:
            check("S21 合成记录已清理", not await ScoreDAO(db).get_records(fx.student))
    finally:
        await engine.dispose()

    fails = [x for x in results if not x]
    print(f"\n{len(results) - len(fails)}/{len(results)} 通过")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
