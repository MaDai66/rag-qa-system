# -*- coding: utf-8 -*-
"""B1 Service 测试：CollectionAuthService 的 can_access / 授权管理。

- 临时数据：假账号 b1_test_member/b1_test_member2、随机 uuid 假知识库，结束统一清理（FK 级联顺带清授权行）。
- 不打印任何真实姓名/密码/正文/密钥；admin 账号只取 id 做布尔断言。
- 输出行全部为 [PASS]/[FAIL] + 简短名称。

运行：<项目虚拟环境 python.exe> tests/b1/test_service_b1.py
"""
import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

LANGCHAT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(LANGCHAT))

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.db_config import test_db_url
from src.models.collection import Collection
from src.models.user import User
from src.models.user_collection import UserCollection
from src.services.collection_auth import CollectionAuthService

TEST_ADMIN = f"t_{uuid4().hex[:24]}"
TEMP_USER = f"t_{uuid4().hex[:24]}"
TEMP_USER2 = f"t_{uuid4().hex[:24]}"
TEMP_COL = uuid4()
TEMP_COL2 = uuid4()

results = []


def check(name, cond):
    results.append((name, bool(cond)))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")


async def main():
    url = test_db_url()
    engine = create_async_engine(url, pool_pre_ping=True)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    admin_id = TEST_ADMIN
    created = False
    try:
        async with maker() as db:
            db.add(User(id=TEST_ADMIN, username=TEST_ADMIN, name="合成测试管理员", role="admin"))
            db.add_all([
                User(id=TEMP_USER, name="b1临时测试账号", username=TEMP_USER,
                     password_hash="b1_fake_hash", role="member", status=1),
                User(id=TEMP_USER2, name="b1临时测试账号2", username=TEMP_USER2,
                     password_hash="b1_fake_hash", role="member", status=1),
                Collection(uuid=TEMP_COL, name="b1临时测试知识库",
                           create_time=datetime.now(timezone.utc)),
                Collection(uuid=TEMP_COL2, name="b1临时测试知识库2",
                           create_time=datetime.now(timezone.utc)),
            ])
            await db.commit()
        created = True

        async with maker() as db:
            svc = CollectionAuthService(db)

            # 1 admin 全局放行（合成 admin 账号，只做布尔断言，不打印任何字段值）
            r = await svc.can_access(admin_id, TEMP_COL) if admin_id else None
            check("admin 对任意存在知识库全局放行", r is not None and r.allowed and r.reason == "admin")

            # 2 member 未授权不能访问
            r = await svc.can_access(TEMP_USER, TEMP_COL)
            check("member 未授权不能访问", (not r.allowed) and r.reason == "no_read_grant")

            # 3 member 获 read 授权后可通过
            granted = await svc.grant_read(TEMP_USER, TEMP_COL)
            check("首次授予返回 created(True)", granted is True)
            r = await svc.can_access(TEMP_USER, TEMP_COL)
            check("member read 授权后可访问", r.allowed and r.reason == "granted")

            # 4 write 不作为当前阶段有效读取授权
            db.add(UserCollection(user_id=TEMP_USER2, collection_id=TEMP_COL2, permission="write"))
            await db.commit()
            r = await svc.can_access(TEMP_USER2, TEMP_COL2)
            check("member 只有 write 授权不能访问", (not r.allowed) and r.reason == "no_read_grant")

            # 5 用户不存在
            r = await svc.can_access("b1_no_such_user", TEMP_COL)
            check("用户不存在返回 user_not_found", (not r.allowed) and r.reason == "user_not_found")

            # 6 知识库不存在
            r = await svc.can_access(TEMP_USER, uuid4())
            check("知识库不存在返回 collection_not_found", (not r.allowed) and r.reason == "collection_not_found")

            # 7 重复授权幂等：不新增记录
            again = await svc.grant_read(TEMP_USER, TEMP_COL)
            check("重复授予返回 already(False)", again is False)
            cnt = (await db.execute(
                select(func.count()).select_from(UserCollection).where(
                    UserCollection.user_id == TEMP_USER,
                    UserCollection.collection_id == TEMP_COL,
                )
            )).scalar()
            check("重复授予后库内仍 1 条", cnt == 1)

            # 8 重复撤销幂等：首次 True、二次 False
            ok1 = await svc.revoke(TEMP_USER, TEMP_COL)
            ok2 = await svc.revoke(TEMP_USER, TEMP_COL)
            check("首次撤销 True、二次撤销 False", ok1 is True and ok2 is False)

            # 9 授权列表查询
            await svc.grant_read(TEMP_USER, TEMP_COL)
            by_user = await svc.list_by_user(TEMP_USER)
            by_col = await svc.list_by_collection(TEMP_COL)
            check("按用户列表正确",
                  len(by_user) == 1 and by_user[0].permission == "read" and by_user[0].collection_id == TEMP_COL)
            check("按知识库列表正确",
                  len(by_col) == 1 and by_col[0].user_id == TEMP_USER)

            # 10 admin 全局放行不依赖授权行
            admin_rows = (await db.execute(
                select(func.count()).select_from(UserCollection).where(UserCollection.user_id == admin_id)
            )).scalar()
            check("admin 无任何授权行", admin_rows == 0)

    finally:
        try:
            if created:
                # 清理：只删本测试创建的临时行（FK 级联自动清授权行）
                async with maker() as db:
                    await db.execute(delete(Collection).where(Collection.uuid.in_([TEMP_COL, TEMP_COL2])))
                    await db.execute(delete(User).where(User.id.in_([TEMP_USER, TEMP_USER2, TEST_ADMIN])))
                    await db.commit()
                    left_grants = (await db.execute(
                        select(func.count()).select_from(UserCollection).where(
                            UserCollection.user_id.in_([TEMP_USER, TEMP_USER2, TEST_ADMIN])
                        )
                    )).scalar()
                    left_users = (await db.execute(
                        select(func.count()).select_from(User).where(User.id.in_([TEMP_USER, TEMP_USER2, TEST_ADMIN]))
                    )).scalar()
                    left_cols = (await db.execute(
                        select(func.count()).select_from(Collection).where(Collection.uuid.in_([TEMP_COL, TEMP_COL2]))
                    )).scalar()
                    check("清理后临时数据归零", left_grants == 0 and left_users == 0 and left_cols == 0)
        finally:
            await engine.dispose()

    fails = [n for n, ok in results if not ok]
    print(f"\n{len(results) - len(fails)}/{len(results)} 通过")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    asyncio.run(main())
