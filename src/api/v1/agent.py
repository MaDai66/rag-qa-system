import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.api_contract import APIContract
from src.core.security import CurrentUser, get_current_user
from src.db.pg_db import get_db
from src.handler.agent.handler import MAX_MESSAGE_CHARS, AgentError, AgentHandler
from src.services.collection_auth import CollectionAuthService
from src.utils.logger import get_logger

logger = get_logger(__name__)

router = APIRouter(tags=["agent"], prefix="/agent")


class AgentChatRequest(BaseModel):
    message: str
    collection_id: str | None = None


@router.post("/chat")
async def chat_with_agent(req: AgentChatRequest, db: AsyncSession = Depends(get_db),
                          user: CurrentUser = Depends(get_current_user)):
    # 身份只从 JWT 取（get_current_user 已按数据库实时核验），请求体只传问题和知识库。
    message = (req.message or "").strip()
    if not message:
        return APIContract.error(400, "message 不能为空")
    if len(message) > MAX_MESSAGE_CHARS:
        return APIContract.error(400, f"message 长度不能超过 {MAX_MESSAGE_CHARS} 字")

    collection_id = (req.collection_id or "").strip() or None
    if collection_id:
        try:
            collection_id = str(uuid.UUID(collection_id))
        except ValueError:
            return APIContract.error(400, f"collection_id 不是合法 UUID: {collection_id}")
        # 路由层授权与 /chat/ 一致：不存在 / 未授权统一 403 同文案，防资源枚举。
        access = await CollectionAuthService(db).can_access(user.id, collection_id)
        if not access.allowed:
            raise HTTPException(status_code=403, detail="无权访问该知识库")

    logger.info(
        "agent chat: user_id=%s, collection_id=%s, 消息长度=%s",
        user.id, collection_id, len(message),
    )

    try:
        data = await AgentHandler().chat(
            user_id=user.id,
            user_name=user.name,
            role=user.role,
            message=message,
            collection_id=collection_id,
            db=db,
        )
    except AgentError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    return APIContract.success(data)
