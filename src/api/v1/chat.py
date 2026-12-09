import logging
import uuid
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from src.core.api_contract import APIContract
from src.core.security import CurrentUser, get_current_user
from src.db.pg_db import get_db
from src.handler.chat_model_handler import ChatModelHandler, CollectionAccessDenied
from src.handler.search import SearchUnavailable
from src.handler.user_history_manager import UserHistoryManager
from src.handler.agent.task_state import STATE_KEY
from src.services.collection_auth import CollectionAuthService
from src.utils.logger import get_logger
logger = get_logger(__name__)

router = APIRouter(tags=["chat"], prefix="/chat")


class ChatRequest(BaseModel):
    message: str
    collection_id: str


@router.post("/")
async def chat_with_user(req: ChatRequest, db: AsyncSession = Depends(get_db),
                         user: CurrentUser = Depends(get_current_user)):

    # B2-B：开放 member 使用 RAG，但必须经过知识库授权。
    # 身份只从 JWT sub 取，get_current_user 已按数据库实时核验（B2-A）；
    # 请求体没有 user_id 字段，不接受任何覆盖登录身份的方式。
    if req.collection_id:
        try:
            uuid.UUID(req.collection_id)
        except ValueError:
            return APIContract.error(400, f"collection_id 不是合法 UUID: {req.collection_id}")

    logger.info(f"用户ID: {user.id}, role: {user.role}, collection_id: {req.collection_id}, 消息长度: {len(req.message)}")

    if req.collection_id:
        # 路由层授权（B2-B）：知识库不存在 / member 未授权 / 归属无效统一 403 同文案，防资源枚举。
        # admin 对存在的知识库放行、对不存在的知识库同样 403（can_access 内部先查知识库存在性）。
        access = await CollectionAuthService(db).can_access(user.id, req.collection_id)
        if not access.allowed:
            raise HTTPException(status_code=403, detail="无权访问该知识库")

    chat_model_handler = ChatModelHandler()
    try:
        if not req.collection_id:
            logger.info("collection_id is None,走通用模式")
            response = await chat_model_handler.get_response(user.id, req.message)
        else:
            logger.info("collection_id is not None,走RAG模式")
            response = await chat_model_handler.get_rag_response(user.id, req.collection_id, req.message, db)
    except CollectionAccessDenied as exc:
        # Handler 层二次授权（B2-B）：覆盖路由层检查与 handler 执行之间授权被撤销的竞态。
        # reason 只进服务端日志，客户端统一 403 通用文案。
        logger.warning(f"Handler 授权拒绝: user_id={user.id}, collection_id={req.collection_id}, reason={exc.reason}")
        raise HTTPException(status_code=403, detail="无权访问该知识库") from exc
    except SearchUnavailable:
        # 检索通道不可用：不调用模型、不让用户看到「知识库没有资料」的错误结论
        logger.warning(f"检索服务不可用: user_id={user.id}, collection_id={req.collection_id}")
        raise HTTPException(status_code=503, detail="知识库检索服务暂时不可用，请稍后重试")

    if not response:
        return APIContract.error(500, "Failed to get response from model")

    return APIContract.success(response)

@router.post("/history")
async def get_history_message_with_user(user: CurrentUser = Depends(get_current_user)):

    user_history = UserHistoryManager()
    messages = await user_history.get_user_history_messages(user.id)

    if not messages:
        return APIContract.success([])

    # 内部任务条件只供下一次 Agent 请求使用。
    for message in messages:
        message.response_metadata.pop(STATE_KEY, None)
    return APIContract.success(messages)

@router.post("/clear-history")
async def clear_history_message_with_user(user: CurrentUser = Depends(get_current_user)):
    logger.info(f"Clearing history for user: {user.id}")
    user_history = UserHistoryManager()
    await user_history.delete_user_history_messages(user.id)

    return APIContract.success("History cleared successfully")
