from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel


class FileBriefDTO(BaseModel):
    """B3-B2 member 文件列表专用 DTO。

    只含展示必需字段：不含 cmetadata（内部元数据）、
    不含服务器路径或存储路径。不修改 admin 现有 FileDTO 返回结构。
    """

    uuid: UUID
    file_name: str
    collection_id: Optional[UUID]
    collection_name: Optional[str] = None
    file_extension: Optional[str]
    create_time: datetime

    model_config = {
        'from_attributes': True
    }
