from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from src.api import router
from src.core.auth_config import init_secret
from src.core.exception_handler import register_exception_handlers
from src.core.embedding_manager import initialize_embeddings
from src.core.score_algo_guard import verify_score_algo
from src.db.pg_db import get_db
from src.utils.logger import get_logger
from src.job.scheduler_setup import scheduled_job
from contextlib import asynccontextmanager
import asyncio

logger = get_logger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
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
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            logger.info("Scheduled job cancelled successfully")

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



