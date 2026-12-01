from typing import AsyncGenerator
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from src.config.loader import load_yaml_config
from pathlib import Path
from src.utils.logger import get_logger

logger = get_logger(__name__)

_db_url: str = None


def _mask_db_url(url: str) -> str:
    """脱敏连接串：保留 scheme/用户名/主机/端口/库名，密码替换为 ***。

    解析失败时返回占位字符串，绝不返回可能含口令的原始串。
    """
    import urllib.parse as _up
    try:
        parsed = _up.urlparse(url)
    except Exception:
        return "<无法解析的连接串>"
    if parsed.password is None:
        return url
    host = parsed.hostname or ""
    netloc = f"{parsed.username or ''}:***@{host}"
    if parsed.port:
        netloc += f":{parsed.port}"
    return _up.urlunparse((parsed.scheme, netloc, parsed.path, "", "", ""))


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    db = None
    try:
        db = async_session()
        yield db
    except Exception as e:
        print(f"数据操作错误: {e}")
        if db and db.in_transaction():  # 如果存在未完成的事务，则回滚
            await db.rollback()
        # 必须抛出去。吞掉的话 FastAPI 只会看到「Response not awaited」，
        # 真正的原因被埋掉，排查全靠猜。
        raise
    finally:
        if db:
            await db.close()
    
def get_db_conn_url() -> str:
    global _db_url
    # 如果已经获取过db url，则直接返回缓存的值
    if _db_url is not None:
        return _db_url
    
    conf = load_yaml_config(
        str((Path(__file__).parent.parent.parent / "conf.yaml").resolve())
    )
    url = conf["db"]["url"]
    # 脱敏日志（Push 前安全修复 A）：只保留 scheme/主机/端口/库名用于排障，
    # 密码一律 ***，绝不把真实口令写进日志。
    logger.info(f"db url: {_mask_db_url(url)}")
    return url

# 添加导入
import psycopg
from psycopg.conninfo import make_conninfo
from sqlalchemy.engine import make_url


def _build_psycopg_conninfo(url: str) -> str:
    """把 SQLAlchemy URL 安全转换为 libpq conninfo，正确转义特殊密码字符。"""
    parsed = make_url(url)
    return make_conninfo(
        user=parsed.username,
        password=parsed.password,
        host=parsed.host,
        port=parsed.port,
        dbname=parsed.database,
    )

# 添加函数
async def create_psycopg_connection():
    """创建 psycopg 异步连接，与 SQLAlchemy 引擎使用相同配置"""
    psycopg_conn_str = _build_psycopg_conninfo(get_db_conn_url())
    return await psycopg.AsyncConnection.connect(psycopg_conn_str)

engine = create_async_engine(
    get_db_conn_url(),
    pool_size=10,
    max_overflow=20,
    pool_recycle=3600,
    pool_pre_ping=True  # 防止连接因长时间空闲而断开
)

async_session = sessionmaker(
    engine, class_=AsyncSession, expire_on_commit=False
)
