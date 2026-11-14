"""给已有用户设置登录凭据（用户名 + 密码哈希 + 角色）。

幂等：重复执行覆盖旧值。密码不写日志、不打印。
C1.2 安全修复：密码改为交互式 getpass 输入，不再通过命令行参数传递
（命令行参数会出现在进程列表，并可能进入 shell 历史）。
用法：
    ../.venv/python.exe scripts/set_password.py \
        --user-id <user.id> --username <登录名> --role admin|member
随后按提示两次输入新密码（不回显）。
"""
import argparse
import asyncio
import sys
from getpass import getpass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.exc import IntegrityError  # noqa: E402

from src.core.security import hash_password  # noqa: E402
from src.db.pg_db import get_db  # noqa: E402
from src.models.user import User  # noqa: E402

MAX_PASSWORD_BYTES = 72
VALID_ROLES = {"admin", "member"}


async def run(args, password) -> int:
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        print(f"错误：密码超过 {MAX_PASSWORD_BYTES} 字节（bcrypt 上限），请换短一点的")
        return 1
    if args.role not in VALID_ROLES:
        print(f"错误：--role 只接受 {sorted(VALID_ROLES)}")
        return 1
    if not args.username.strip():
        print("错误：--username 不能为空")
        return 1

    async for db in get_db():
        result = await db.execute(select(User).where(User.id == args.user_id))
        user = result.scalar_one_or_none()
        if user is None:
            print(f"错误：找不到 id={args.user_id} 的用户")
            return 1
        if not user.name:
            print(f"错误：该用户 name 为空，UserDTO 要求非空。先补名字再设密码：\n"
                  f'  UPDATE "user" SET name = \'...\' WHERE id = \'{args.user_id}\';')
            return 1

        user.username = args.username.strip()
        user.password_hash = hash_password(password)
        user.role = args.role
        user.status = 1
        try:
            await db.commit()
        except IntegrityError as e:
            print(f"错误：写入失败（多半是 username 和别的用户重复）：{e}")
            return 1

        print(f"已设置：id={user.id}  name={user.name}  username={user.username}  role={user.role}")
        return 0
    print("错误：拿不到数据库会话")
    return 1


def _prompt_password() -> str:
    """交互式输入密码（不回显），两次一致才返回。返回码 1 表示输入不合规。"""
    password = getpass("请输入新密码（不回显）：")
    if not password:
        print("错误：密码不能为空")
        sys.exit(1)
    confirm = getpass("请再次输入新密码：")
    if password != confirm:
        print("错误：两次输入的密码不一致")
        sys.exit(1)
    return password


def main() -> int:
    parser = argparse.ArgumentParser(description="给已有用户设置登录凭据（幂等）")
    parser.add_argument("--user-id", required=True, help="user 表主键 id")
    parser.add_argument("--username", required=True, help="登录用户名（唯一）")
    parser.add_argument("--role", required=True, choices=sorted(VALID_ROLES), help="admin 或 member")
    args = parser.parse_args()
    password = _prompt_password()
    return asyncio.run(run(args, password))


if __name__ == "__main__":
    sys.exit(main())
