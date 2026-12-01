# -*- coding: utf-8 -*-
"""测试专用：把 FastAPI 应用的数据库访问重定向到 langchat_test。

背景：
- 测试 fixture 的 engine 由 test_db_url() 创建，但 src.main 的 app 在导入时
  会按 conf.yaml 创建指向开发库的 engine。
- 请求路径中既存在 Depends(get_db)，也存在直接调用 get_db() 的 handler
  （chat/search/prompt 等），以及 create_psycopg_connection() 读取连接串。

本模块做三件事（全部可恢复）：
1. app.dependency_overrides[get_db] -> 使用测试 maker 的依赖。
2. src.db.pg_db.async_session -> 测试 maker，覆盖直接调用 get_db() 的路径。
3. src.db.pg_db._db_url -> 测试连接串，覆盖 create_psycopg_connection()。

注意：
- 不创建、不释放 engine；调用方负责自己 engine 的 dispose。
- 依赖是进程级全局状态，同一进程内不要并发运行多个测试；测试脚本需串行。
"""
from contextlib import asynccontextmanager

import src.db.pg_db as pg_db
from src.db.pg_db import get_db

_MISSING = object()


def _make_test_get_db(maker):
    async def _test_get_db():
        session = maker()
        try:
            yield session
        except Exception:
            if session.in_transaction():
                await session.rollback()
            raise
        finally:
            await session.close()

    return _test_get_db


@asynccontextmanager
async def redirect_app_db(app, maker, db_url: str):
    """在上下文内把 app 的所有数据库访问指向测试库；退出时恢复原状态。"""
    old_override = app.dependency_overrides.get(get_db, _MISSING)
    old_async_session = pg_db.async_session
    old_db_url = pg_db._db_url

    app.dependency_overrides[get_db] = _make_test_get_db(maker)
    pg_db.async_session = maker
    pg_db._db_url = db_url
    try:
        yield
    finally:
        if old_override is _MISSING:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = old_override
        pg_db.async_session = old_async_session
        pg_db._db_url = old_db_url
