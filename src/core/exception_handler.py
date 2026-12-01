from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.core.api_contract import APIContract
from src.core.response_code import ResponseCode

from src.utils.logger import get_logger
logger = get_logger(__name__)

def handle_db_exceptions(func):
    async def wrapper(*args, **kwargs):
        self = args[0]  # 获取类实例
        try:
            return await func(*args, **kwargs)
        except SQLAlchemyError as exc:
            logger.error("Database operation failed in %s: %s", func.__name__, type(exc).__name__)
            await self.db.rollback()  # 回滚事务
            raise
    return wrapper

def register_exception_handlers(app: FastAPI):
    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException):
        # 401/403 也包成 APIContract 形状。不包的话默认是 {"detail": ...}，
        # 前端 api.js 只读 message 字段，用户只会看到 HTTP 401 Unauthorized。
        return JSONResponse(
            status_code=exc.status_code,
            content=APIContract.error(exc.status_code, exc.detail),
        )

    @app.exception_handler(SQLAlchemyError)
    async def sqlalchemy_exception_handler(request: Request, exc: SQLAlchemyError):
        _log_request_error(request, exc)
        return JSONResponse(
            status_code=ResponseCode.INTERNAL_SERVER_ERROR,
            content=APIContract.error(
                ResponseCode.INTERNAL_SERVER_ERROR,
                "Database operation failed. Please try again later.",
            ),
        )

    @app.exception_handler(Exception)
    async def general_exception_handler(request: Request, exc: Exception):
        _log_request_error(request, exc)
        return JSONResponse(
            status_code=ResponseCode.INTERNAL_SERVER_ERROR,
            content=APIContract.error(
                ResponseCode.INTERNAL_SERVER_ERROR,
                "An unexpected error occurred. Please try again later.",
            ),
        )


def _log_request_error(request: Request, exc: Exception) -> None:
    route = getattr(request.scope.get("route"), "path", None)
    logger.error("Request failed: %s %s error=%s", request.method, route or "<unknown>",
                 type(exc).__name__)
