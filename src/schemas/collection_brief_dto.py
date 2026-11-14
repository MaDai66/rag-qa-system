from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel


class CollectionBriefDTO(BaseModel):
    """B3-B1 member 授权知识库列表专用 DTO。

    只含展示必需字段，不含 cmetadata 等内部元数据；
    不修改现有 CollectionDTO（admin 接口）的字段语义。
    """

    uuid: UUID
    name: Optional[str]
    create_time: datetime

    model_config = {
        'from_attributes': True
    }
