from src.api.v1.dicts import router as dicts_router
from src.api.v1.users import router as users_router
from src.api.v1.chat import router as chat_router
from src.api.v1.files import router as files_router
from src.api.v1.chunks import router as chunks_router
from src.api.v1.collections import router as collections_router
from src.api.v1.auth import router as auth_router
from src.api.v1.grants import router as grants_router
from src.api.v1.scores import router as scores_router
from src.api.v1.agent import router as agent_router

__all__ = [
    "dicts_router",
    "users_router",
    "chat_router",
    "files_router",
    "chunks_router",
    "collections_router",
    "auth_router",
    "grants_router",
    "scores_router",
    "agent_router",
]
