"""按需核对原始成绩数据集的数量。此脚本不会被 pytest 自动收集。"""

import asyncio
import sys
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.db_config import test_db_url


async def main() -> int:
    expected = (4881, 1960, 21, 16, 5, 16, 4)
    engine = create_async_engine(test_db_url(), hide_parameters=True)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("SET TRANSACTION READ ONLY"))
            counts = (await conn.execute(text("""
                SELECT
                    (SELECT count(*) FROM score_records WHERE version_status = 'approved'),
                    (SELECT count(*) FROM score_students),
                    (SELECT count(*) FROM score_major_mappings),
                    (SELECT count(*) FROM score_major_mappings WHERE status = 'approved'),
                    (SELECT count(*) FROM score_major_mappings WHERE status = 'pending'),
                    (SELECT count(*) FROM score_major_mapping_audit),
                    (SELECT count(*) FROM score_semesters)
            """))).one()
    finally:
        await engine.dispose()

    labels = ("正式成绩", "学生", "专业映射", "已批准映射", "待审核映射", "映射审核记录", "学期")
    for label, count, target in zip(labels, counts, expected):
        print(f"{label}：{count} / 预期 {target}")
    return int(tuple(counts) != expected)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
