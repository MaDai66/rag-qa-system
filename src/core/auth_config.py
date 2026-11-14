"""JWT 签名密钥的加载与缓存。

密钥存 data_dictionary（key=auth_secret），和模型 Key 同一张运行期配置表。
只在启动时读一次（init_secret），运行中改表不生效，要重启。
"""
import os

from src.db.pg_db import get_db
from src.services.data_dictionary_service import DataDictionaryService
from src.utils.logger import get_logger

logger = get_logger(__name__)

AUTH_SECRET_KEY = "auth_secret"

_secret: bytes | None = None


async def init_secret() -> None:
    """启动时加载 auth_secret；没有就生成 64 字符 hex 落库。密钥值不打日志。"""
    global _secret

    async for db in get_db():
        dict_service = DataDictionaryService(db)
        record = await dict_service.get_by_key(AUTH_SECRET_KEY)

        if record is not None:
            if record.value:
                _secret = record.value.encode("utf-8")
                logger.info("auth_secret loaded from data_dictionary")
                return
            # 行存在但值为空：回填一个新密钥
            raw = os.urandom(32)
            await dict_service.update_by_key(AUTH_SECRET_KEY, raw.hex())
            # 运行时密钥与库内字符串同一字节形式：hex 字符串的 UTF-8 编码（64 字节）
            _secret = raw.hex().encode("utf-8")
            logger.info("auth_secret row was empty, regenerated")
            return

        raw = os.urandom(32)
        await dict_service.create(key=AUTH_SECRET_KEY, value=raw.hex())
        # 运行时密钥与库内字符串同一字节形式：hex 字符串的 UTF-8 编码（64 字节）
        _secret = raw.hex().encode("utf-8")
        logger.info("auth_secret not found, generated and saved to data_dictionary")
        return

    raise RuntimeError("failed to initialize auth_secret: no database session")


def get_secret() -> bytes:
    """同步读取已缓存的密钥。init_secret() 跑完之后才可用。"""
    if _secret is None:
        raise RuntimeError("auth_secret not initialized: init_secret() must run at startup")
    return _secret
