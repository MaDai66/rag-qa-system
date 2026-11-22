from datetime import datetime, timezone
import sys
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import text

from src.utils.logger import get_logger

logger = get_logger(__name__)

# 项目根 = langchat/（src/core/score_algo_guard.py 向上两级），scripts 与 src 同级
PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"

STATUS = {
    "ok": None,
    "reason": None,
    "checked_at": None,
}


def _set_failure(reason: str) -> dict:
    """统一记录校验失败状态。"""
    STATUS["ok"] = False
    STATUS["reason"] = reason
    STATUS["checked_at"] = datetime.now(timezone.utc).isoformat()
    return STATUS


def require_algo_verified() -> None:
    """成绩查询接口的校验门禁。"""
    if STATUS["ok"] is not True:
        raise HTTPException(
            status_code=503,
            detail="算法版本校验未通过，成绩查询暂不可用",
        )


async def verify_score_algo(db) -> dict:
    """校验当前算法代码与数据库登记的版本、摘要和规范指纹。"""

    # 开始校验，先清除上一次的状态
    STATUS["ok"] = None
    STATUS["reason"] = None
    STATUS["checked_at"] = None

    try:
        # 1. 计算当前代码的摘要和规范指纹
        # 延迟导入：模块顶层导入一旦失败会让整个应用起不来，必须落在异常处理范围内
        if str(SCRIPTS_DIR) not in sys.path:
            sys.path.insert(0, str(SCRIPTS_DIR))
        import score_algo_digest

        result = score_algo_digest.compute()

        digest = result["digest"]
        fingerprint = result["spec_fingerprint"]
        spec_version = result["spec_version"]

        # 只接受当前代码支持的规范版本
        if spec_version != "v2":
            return _set_failure(
                f"当前代码不支持的算法规范版本：{spec_version}"
            )

        # 2. 查询已发布的算法版本
        rows = (
            await db.execute(
                text("""
                    SELECT algo_version
                    FROM score_algo_versions
                    WHERE status = 'published'
                """)
            )
        ).mappings().all()

        if len(rows) == 0:
            return _set_failure("未找到已发布的算法版本")

        if len(rows) > 1:
            return _set_failure("存在多个已发布的算法版本")

        algo_version = rows[0]["algo_version"]

        # 3. 根据算法版本和当前规范版本查询摘要登记
        registry_rows = (
            await db.execute(
                text("""
                    SELECT spec_version, code_digest
                    FROM score_algo_digest_registry
                    WHERE algo_version = :algo_version
                      AND spec_version = :spec_version
                """),
                {"algo_version": algo_version, "spec_version": spec_version},
            )
        ).mappings().all()

        if len(registry_rows) == 0:
            return _set_failure(
                f"未找到算法版本 {algo_version} 在 {spec_version} 下的摘要登记"
            )

        if len(registry_rows) > 1:
            return _set_failure(
                f"算法版本 {algo_version} 在 {spec_version} 下存在多条摘要登记"
            )

        registry_spec_version = registry_rows[0]["spec_version"]
        registry_code_digest = registry_rows[0]["code_digest"]

        # 4. 比较登记的规范版本
        if registry_spec_version != spec_version:
            return _set_failure(
                f"spec_version 不匹配："
                f"{registry_spec_version} != {spec_version}"
            )

        # 5. 比较登记的代码摘要
        if registry_code_digest != digest:
            return _set_failure(
                f"code_digest 不匹配："
                f"{registry_code_digest} != {digest}"
            )

        # 6. 根据规范版本查询规范指纹
        spec_rows = (
            await db.execute(
                text("""
                    SELECT spec_version, spec_fingerprint
                    FROM score_algo_specs
                    WHERE spec_version = :spec_version
                """),
                {"spec_version": registry_spec_version},
            )
        ).mappings().all()

        if len(spec_rows) == 0:
            return _set_failure(
                f"未找到规范版本 {registry_spec_version} 的记录"
            )

        if len(spec_rows) > 1:
            return _set_failure(
                f"规范版本 {registry_spec_version} 存在多条记录"
            )

        db_spec_fingerprint = spec_rows[0]["spec_fingerprint"]

        # 7. 比较规范指纹
        if db_spec_fingerprint != fingerprint:
            return _set_failure(
                f"spec_fingerprint 不匹配："
                f"{db_spec_fingerprint} != {fingerprint}"
            )

        # 8. 所有检查通过
        STATUS["ok"] = True
        STATUS["reason"] = None
        STATUS["checked_at"] = datetime.now(timezone.utc).isoformat()

        return STATUS

    except SystemExit as exc:
        # compute() 在源码段缺失时用 SystemExit 中止，不是 Exception 子类，单独捕获
        logger.exception("算法摘要计算中断（SystemExit）")
        return _set_failure(f"算法摘要计算中断：{exc}")

    except Exception as exc:
        # asyncio.CancelledError / KeyboardInterrupt 属于 BaseException，不会被这里捕获
        logger.exception("算法版本校验异常")
        return _set_failure(f"算法版本校验异常：{type(exc).__name__}")
