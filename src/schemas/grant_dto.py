from uuid import UUID

from pydantic import BaseModel


class GrantRequest(BaseModel):
    """授予授权请求体。

    permission 默认 read；B1 阶段路由层只接受 read，write/manage/其他值一律 400。
    """

    user_id: str
    collection_id: UUID
    permission: str = "read"
