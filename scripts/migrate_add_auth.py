"""给 user 表加登录认证五列 + username 部分唯一索引。

幂等：所有语句带 IF NOT EXISTS，可重复执行。
用法：
    ../.venv/python.exe scripts/migrate_add_auth.py            # 执行
    ../.venv/python.exe scripts/migrate_add_auth.py --dry-run  # 只打印 SQL
"""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text  # noqa: E402

from src.db.pg_db import get_db  # noqa: E402

DDL_STATEMENTS = [
    'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS username      varchar(64);',
    'ALTER TABLE "user" ADD COLUMN IF NOT EXISTS password_hash varchar(100);',
    "ALTER TABLE \"user\" ADD COLUMN IF NOT EXISTS role          varchar(16) NOT NULL DEFAULT 'member';",
    "ALTER TABLE \"user\" ADD COLUMN IF NOT EXISTS status        smallint    NOT NULL DEFAULT 1;",
    "ALTER TABLE \"user\" ADD COLUMN IF NOT EXISTS create_time   timestamptz NOT NULL DEFAULT now();",
    'CREATE UNIQUE INDEX IF NOT EXISTS uk_user_username '
    '    ON "user"(username) WHERE username IS NOT NULL;',
]


async def run(dry_run: bool) -> int:
    async for db in get_db():
        for stmt in DDL_STATEMENTS:
            if dry_run:
                print(stmt)
                continue
            await db.execute(text(stmt))
        if dry_run:
            print("\n[dry-run] 未执行任何 SQL")
            return 0
        await db.commit()
        print("迁移完成：user 表已加 5 列 + 唯一索引 uk_user_username")
        return 0
    print("错误：拿不到数据库会话")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="user 表登录认证迁移（幂等）")
    parser.add_argument("--dry-run", action="store_true", help="只打印 SQL，不执行")
    args = parser.parse_args()
    return asyncio.run(run(args.dry_run))


if __name__ == "__main__":
    sys.exit(main())
