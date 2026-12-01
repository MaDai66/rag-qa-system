from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from src.api import router
from src.core.auth_config import init_secret
from src.core.exception_handler import register_exception_handlers
from src.core.embedding_manager import initialize_embeddings
from src.core.score_algo_guard import verify_score_algo
from src.db.pg_db import get_db
from src.utils.logger import get_logger
from src.core.close_report import CloseReport
from src.job.scheduler_setup import scheduled_job
from contextlib import asynccontextmanager
import asyncio

logger = get_logger(__name__)

SCHEDULER_STOP_TIMEOUT = 5.0


def _batch_state(report: CloseReport | None) -> str:
    if report is None:
        return "none"
    if report.complete and report.ok:
        return "clean"
    if report.complete:
        return "failed"
    if report.timed_out:
        return "timeout"
    return "incomplete"


def _log_close_report(name: str, report: CloseReport) -> None:
    counts = (
        f"attempted={report.attempted} closed={report.closed} failed={report.failed} "
        f"pending={report.pending} unknown={report.unknown} "
        f"unresolved={report.unresolved} registration_failed={report.registration_failed} "
        f"live_tasks={report.live_tasks} pending_closes={report.pending_closes} "
        f"pending_entries={report.pending_entries} "
        f"unattributed={report.unattributed_pending} "
        f"elapsed_ms={report.elapsed_ms:.1f}"
    )
    if report.complete and report.ok:
        logger.info("%s CloseReport batch clean: %s", name, counts)
    elif report.complete:
        logger.error(
            "%s CloseReport batch finalized with failures "
            "(failed means not confirmed success, not necessarily physically open): %s errors=%s",
            name, counts, report.errors,
        )
    elif report.timed_out:
        logger.error(
            "%s CloseReport batch timed out: %s errors=%s",
            name, counts, report.errors,
        )
    else:
        logger.error(
            "%s CloseReport batch incomplete: %s errors=%s",
            name, counts, report.errors,
        )

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 生命周期策略：同一进程只支持一次 lifespan。
    # 在启动阶段就实例化两个 singleton，使其 asyncio.Event/Lock 绑定当前事件循环，
    # 并在检测到已使用/已关闭的旧实例时明确失败，不做不安全的状态重置。
    from src.handler.chat_model_handler import ChatModelHandler
    from src.handler.user_history_manager import UserHistoryManager
    ChatModelHandler().assert_can_start_lifespan()
    UserHistoryManager().assert_can_start_lifespan()

    # 应用启动时初始化 embeddings
    try:
        await initialize_embeddings()
        logger.info("Embeddings model initialized successfully")
    except Exception as e:
        logger.error(f"Failed to initialize embeddings: {e}")
        raise

    # 认证密钥：从 data_dictionary 加载，没有就生成落库
    await init_secret()
    logger.info("Auth secret initialized")

    # 算法版本校验：只决定成绩算法类接口是否放行，失败或异常都不阻止应用启动
    status = None
    try:
        async for db in get_db():
            status = await verify_score_algo(db)
    except Exception:
        # verify_score_algo 内部已兜底；这里再包一层，防止未来改动让校验异常外溢到启动流程
        logger.exception("Score algo verify raised unexpectedly")
    if status is not None and status["ok"] is True:
        logger.info("Score algo verify passed")
    else:
        logger.warning(
            f"Score algo verify not passed, algorithm endpoints are gated: "
            f"{status['reason'] if status else '校验未完成'}"
        )

    # 启动时创建后台任务
    task = asyncio.create_task(scheduled_job())
    logger.info("Scheduled job started")
    
    try:
        yield
    finally:
        scheduler_ok = True
        scheduler_status = "stopped"
        shutdown_cancelled = None
        fatal_base_exc = None
        chat_report = None
        chat_error = None
        history_report = None
        history_error = None

        # scheduler：超时后不再等待，继续关闭 manager。
        task.cancel()
        try:
            done, pending = await asyncio.wait(
                {task}, timeout=SCHEDULER_STOP_TIMEOUT
            )
        except asyncio.CancelledError as exc:
            shutdown_cancelled = exc
            scheduler_ok = False
            scheduler_status = "external_cancelled"
            logger.warning("shutdown 收到外部取消，scheduler 停止等待被中断")
        except Exception:
            scheduler_ok = False
            scheduler_status = "error"
            logger.exception("scheduler stop failed during shutdown")
        except BaseException as exc:
            fatal_base_exc = exc
            scheduler_ok = False
            scheduler_status = "fatal"
            logger.critical(
                "scheduler 停止等待被 %s 中断", type(exc).__name__,
                exc_info=exc,
            )
        else:
            if pending:
                scheduler_ok = False
                scheduler_status = "timeout"
                logger.error(
                    "scheduler stop timeout after %.1fs; task 仍 pending，继续关闭 manager",
                    SCHEDULER_STOP_TIMEOUT,
                )
            elif task in done:
                if task.cancelled():
                    scheduler_status = "cancelled"
                    logger.info("scheduler cancelled successfully")
                else:
                    try:
                        task_exc = task.exception()
                    except BaseException as exc:
                        task_exc = exc
                    if task_exc is None:
                        logger.info("scheduler stopped")
                    elif isinstance(task_exc, asyncio.CancelledError):
                        scheduler_status = "cancelled"
                        logger.info("scheduler cancelled successfully")
                    elif isinstance(task_exc, (KeyboardInterrupt, SystemExit)):
                        fatal_base_exc = task_exc
                        scheduler_ok = False
                        scheduler_status = "fatal"
                        logger.critical(
                            "scheduler raised %s during shutdown",
                            type(task_exc).__name__, exc_info=task_exc,
                        )
                    else:
                        scheduler_ok = False
                        scheduler_status = "error"
                        logger.error(
                            "scheduler exception during shutdown: %s",
                            type(task_exc).__name__, exc_info=task_exc,
                        )
            else:
                scheduler_ok = False
                scheduler_status = "unknown"
                logger.error("scheduler wait returned neither done nor pending")

        # Chat 和 History 独立关闭；Chat 的异常/取消不能跳过 History。
        try:
            try:
                from src.handler.chat_model_handler import ChatModelHandler
                chat_report = await ChatModelHandler().aclose_chains()
            except asyncio.CancelledError as exc:
                shutdown_cancelled = shutdown_cancelled or exc
                logger.warning("ChatModelHandler close cancelled during shutdown")
            except Exception as exc:
                chat_error = exc
                logger.exception("ChatModelHandler close failed")
            except BaseException as exc:
                if fatal_base_exc is None:
                    fatal_base_exc = exc
                logger.critical(
                    "ChatModelHandler close interrupted by %s",
                    type(exc).__name__, exc_info=exc,
                )
        finally:
            try:
                from src.handler.user_history_manager import UserHistoryManager
                history_report = await UserHistoryManager().aclose_all()
            except asyncio.CancelledError as exc:
                shutdown_cancelled = shutdown_cancelled or exc
                logger.warning("UserHistoryManager close cancelled during shutdown")
            except Exception as exc:
                history_error = exc
                logger.exception("UserHistoryManager close failed")
            except BaseException as exc:
                if fatal_base_exc is None:
                    fatal_base_exc = exc
                logger.critical(
                    "UserHistoryManager close interrupted by %s",
                    type(exc).__name__, exc_info=exc,
                )

        if chat_report is not None:
            _log_close_report("ChatModelHandler", chat_report)
        elif chat_error is None and shutdown_cancelled is None and fatal_base_exc is None:
            logger.error("ChatModelHandler close returned no report")
        if chat_error is not None:
            logger.error("ChatModelHandler close error: %s", type(chat_error).__name__)

        if history_report is not None:
            _log_close_report("UserHistoryManager", history_report)
        elif history_error is None and shutdown_cancelled is None and fatal_base_exc is None:
            logger.error("UserHistoryManager close returned no report")
        if history_error is not None:
            logger.error("UserHistoryManager close error: %s", type(history_error).__name__)

        clean = (
            scheduler_ok
            and shutdown_cancelled is None
            and fatal_base_exc is None
            and chat_error is None
            and history_error is None
            and chat_report is not None
            and history_report is not None
            and chat_report.complete
            and chat_report.ok
            and history_report.complete
            and history_report.ok
        )
        if shutdown_cancelled is not None:
            shutdown_status = "cancelled"
        elif clean:
            shutdown_status = "clean"
        else:
            shutdown_status = "degraded"

        if shutdown_status == "clean":
            logger.info(
                "shutdown status=clean (CloseReport batch only; "
                "does not cover historical failures)"
            )
        else:
            logger.critical(
                "shutdown status=%s (CloseReport is batch-scoped): "
                "scheduler=%s chat_batch=%s history_batch=%s "
                "chat_error=%s history_error=%s fatal=%s",
                shutdown_status, scheduler_status,
                _batch_state(chat_report), _batch_state(history_report),
                type(chat_error).__name__ if chat_error else None,
                type(history_error).__name__ if history_error else None,
                type(fatal_base_exc).__name__ if fatal_base_exc else None,
            )

        if fatal_base_exc is not None:
            raise fatal_base_exc
        if shutdown_cancelled is not None:
            raise shutdown_cancelled

app = FastAPI(lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Allows all origins
    allow_credentials=True,
    allow_methods=["*"],  # Allows all methods
    allow_headers=["*"],  # Allows all headers
)

app.include_router(router)

register_exception_handlers(app)



