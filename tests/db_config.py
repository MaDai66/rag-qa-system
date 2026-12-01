# -*- coding: utf-8 -*-
"""测试统一数据库连接（S10-A1）。

测试会 INSERT/UPDATE/DELETE 临时数据，必须用管理账号（postgres）连接；
应用运行账号 langchat_app 没有这些写权限，也不能复用 conf.yaml（那已是 app 账号）。

配置方式（Git Bash）：
    export LANGCHAT_TEST_DATABASE_URL='postgresql+asyncpg://postgres:<密码>@127.0.0.1:5432/langchat_test'

安全约束：
- 变量缺失时明确报错退出，不回退 conf.yaml；
- 目标库必须是本地独立测试库 langchat_test，禁止连接开发库 langchat；
- 只允许 127.0.0.1 / localhost；
- 连接串里不能出现 langchat_app（应用账号）。
"""
import os
import sys
import urllib.parse

REQUIRED_DB = "langchat_test"
DEVELOPMENT_DB = "langchat"
APP_ROLE = "langchat_app"


def test_db_url() -> str:
    url = os.getenv("LANGCHAT_TEST_DATABASE_URL", "").strip()
    if not url:
        print("[STOP] 未设置 LANGCHAT_TEST_DATABASE_URL（测试必须使用管理账号，不复用 conf.yaml）")
        print("  export LANGCHAT_TEST_DATABASE_URL="
              "'postgresql+asyncpg://postgres:<密码>@127.0.0.1:5432/langchat_test'")
        sys.exit(2)

    parsed = urllib.parse.urlparse(url.replace("+asyncpg", "").replace("+psycopg", ""))
    db_name = parsed.path.lstrip("/")
    if db_name == DEVELOPMENT_DB:
        print(f"[STOP] 测试禁止连接开发库 {DEVELOPMENT_DB}，"
              f"必须使用本地独立测试库 {REQUIRED_DB}")
        sys.exit(2)
    if db_name != REQUIRED_DB:
        print(f"[STOP] LANGCHAT_TEST_DATABASE_URL 必须指向本地测试库 {REQUIRED_DB}，"
              f"当前库名: {db_name or '（空）'}")
        sys.exit(2)
    if (parsed.username or "") == APP_ROLE:
        print(f"[STOP] 测试不能用应用账号 {APP_ROLE}（缺少临时数据写权限），请用管理账号")
        sys.exit(2)
    if parsed.hostname not in ("127.0.0.1", "localhost"):
        print(f"[STOP] 测试只允许连接本地数据库，当前主机: {parsed.hostname}")
        sys.exit(2)
    return url


# helper 不是测试：禁止 pytest 在本模块及所有 import 它的测试模块中收集
test_db_url.__test__ = False
