# -*- coding: utf-8 -*-
"""B2-A can_access 服务层测试（D 矩阵）。

覆盖：
D1 admin 访问存在的 collection 成功（reason=admin）。
D2 admin 不需要 user_collection 授权记录。
D3 member 访问已授权（read）collection 成功（reason=granted）。
D4 member 访问未授权 collection 失败（no_read_grant）。
D5 member 访问不存在的 collection 失败（collection_not_found）。
D6 停用 member（即使有 read 授权行）失败（user_disabled）。
D7 不存在的用户失败（user_not_found）。
D8 member 的 write/manage 授权不能当 read 放行（no_read_grant）。
D9 停用 admin 不放行（user_disabled）。
D10 admin 访问不存在的 collection 也拒绝（collection_not_found，B2-A 新顺序）。

临时数据：假账号 b2_can_member(启用)/b2_can_disabled(停用)/b2_can_dis_admin(停用 admin)、
5 个随机 uuid 假知识库，结束统一清理（FK 级联清授权行）。
合成 admin 只取 id 做布尔断言，不打印任何字段值。

运行：PYTHONIOENCODING=utf-8 .venv/python.exe tests/b2/test_can_access_b2.py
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
TEMP_MEMBER = f"t_{uuid4().hex[:24]}"
TEMP_DISABLED = f"t_{uuid4().hex[:24]}"
TEMP_DIS_ADMIN = f"t_{uuid4().hex[:24]}"
COL_READ = uuid4()
COL_WRITE = uuid4()
COL_MANAGE = uuid4()
COL_NONE = uuid4()
COL_DIS = uuid4()

results = []


def check(name, cond):
    results.append(bool(cond))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")


async def main():
    url = test_db_url()
    engine = create_async_engine(url, pool_pre_ping=True)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    created = False
    try:
        async with maker() as db:
            admin_id = TEST_ADMIN


            db.add(User(id=TEST_ADMIN, username=TEST_ADMIN, name="合成测试管理员", role="admin"))
            db.add_all([
                User(id=TEMP_MEMBER, name="b2授权测试会员", username=TEMP_MEMBER,
                     password_hash="b2_fake_hash", role="member", status=1),
                User(id=TEMP_DISABLED, name="b2授权测试停用会员", username=TEMP_DISABLED,
                     password_hash="b2_fake_hash", role="member", status=0),
                User(id=TEMP_DIS_ADMIN, name="b2授权测试停用管理员", username=TEMP_DIS_ADMIN,
                     password_hash="b2_fake_hash", role="admin", status=0),
                Collection(uuid=COL_READ, name="b2授权测试库-read", create_time=datetime.now(timezone.utc)),
                Collection(uuid=COL_WRITE, name="b2授权测试库-write", create_time=datetime.now(timezone.utc)),
                Collection(uuid=COL_MANAGE, name="b2授权测试库-manage", create_time=datetime.now(timezone.utc)),
                Collection(uuid=COL_NONE, name="b2授权测试库-none", create_time=datetime.now(timezone.utc)),
                Collection(uuid=COL_DIS, name="b2授权测试库-dis", create_time=datetime.now(timezone.utc)),
            ])
            await db.commit()
        created = True

        async with maker() as db:
            svc = CollectionAuthService(db)

            db.add_all([
                UserCollection(user_id=TEMP_MEMBER, collection_id=COL_READ, permission="read"),
                UserCollection(user_id=TEMP_MEMBER, collection_id=COL_WRITE, permission="write"),
                UserCollection(user_id=TEMP_MEMBER, collection_id=COL_MANAGE, permission="manage"),
                # 停用会员也挂一条 read 授权：状态检查必须先于授权放行
                UserCollection(user_id=TEMP_DISABLED, collection_id=COL_DIS, permission="read"),
            ])
            await db.commit()

            # D1 admin 访问存在的库成功
            r = await svc.can_access(admin_id, COL_READ)
            check("D1 admin 访问存在的知识库放行 (reason=admin)", r.allowed and r.reason == "admin")

            # D2 admin 无需授权记录
            admin_rows = (await db.execute(
                select(func.count()).select_from(UserCollection).where(UserCollection.user_id == admin_id)
            )).scalar()
            check("D2 admin 无任何授权记录", admin_rows == 0)

            # D3 member read 授权通过
            r = await svc.can_access(TEMP_MEMBER, COL_READ)
            check("D3 member read 授权通过 (reason=granted)", r.allowed and r.reason == "granted")

            # D4 member 未授权库拒绝
            r = await svc.can_access(TEMP_MEMBER, COL_NONE)
            check("D4 member 未授权库拒绝 (reason=no_read_grant)",
                  (not r.allowed) and r.reason == "no_read_grant")

            # D5 member 不存在的库拒绝
            r = await svc.can_access(TEMP_MEMBER, uuid4())
            check("D5 member 不存在的库拒绝 (reason=collection_not_found)",
                  (not r.allowed) and r.reason == "collection_not_found")

            # D6 停用 member 拒绝（即使有 read 授权行）
            r = await svc.can_access(TEMP_DISABLED, COL_DIS)
            check("D6 停用 member 拒绝 (reason=user_disabled)",
                  (not r.allowed) and r.reason == "user_disabled")

            # D7 不存在用户拒绝
            r = await svc.can_access("b2_no_such_user", COL_READ)
            check("D7 不存在用户拒绝 (reason=user_not_found)",
                  (not r.allowed) and r.reason == "user_not_found")

            # D8 write/manage 不能当 read 放行
            r = await svc.can_access(TEMP_MEMBER, COL_WRITE)
            ok_w = (not r.allowed) and r.reason == "no_read_grant"
            r = await svc.can_access(TEMP_MEMBER, COL_MANAGE)
            ok_m = (not r.allowed) and r.reason == "no_read_grant"
            check("D8 write/manage 授权不放行 (reason=no_read_grant)", ok_w and ok_m)

            # D9 停用 admin 不放行
            r = await svc.can_access(TEMP_DIS_ADMIN, COL_READ)
            check("D9 停用 admin 拒绝 (reason=user_disabled)",
                  (not r.allowed) and r.reason == "user_disabled")

            # D10 admin 访问不存在的库也拒绝（B2-A 新顺序：知识库检查先于角色）
            r = await svc.can_access(admin_id, uuid4())
            check("D10 admin 访问不存在的库拒绝 (reason=collection_not_found)",
                  (not r.allowed) and r.reason == "collection_not_found")

    finally:
        try:
            if created:
                # 清理：只删本测试创建的临时行（FK 级联自动清授权行）
                async with maker() as db:
                    await db.execute(delete(Collection).where(
                        Collection.uuid.in_([COL_READ, COL_WRITE, COL_MANAGE, COL_NONE, COL_DIS])))
                    await db.execute(delete(User).where(
                        User.id.in_([TEMP_MEMBER, TEMP_DISABLED, TEMP_DIS_ADMIN, TEST_ADMIN])))
                    await db.commit()
                    left_grants = (await db.execute(
                        select(func.count()).select_from(UserCollection).where(
                            UserCollection.user_id.in_([TEMP_MEMBER, TEMP_DISABLED, TEMP_DIS_ADMIN, TEST_ADMIN])
                        )
                    )).scalar()
                    left_users = (await db.execute(
                        select(func.count()).select_from(User).where(
                            User.id.in_([TEMP_MEMBER, TEMP_DISABLED, TEMP_DIS_ADMIN, TEST_ADMIN])
                        )
                    )).scalar()
                    left_cols = (await db.execute(
                        select(func.count()).select_from(Collection).where(
                            Collection.uuid.in_([COL_READ, COL_WRITE, COL_MANAGE, COL_NONE, COL_DIS])
                        )
                    )).scalar()
                    check("清理后临时数据归零", left_grants == 0 and left_users == 0 and left_cols == 0)
        finally:
            await engine.dispose()

    fails = [ok for ok in results if not ok]
    print(f"\n{len(results) - len(fails)}/{len(results)} 通过")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    asyncio.run(main())
