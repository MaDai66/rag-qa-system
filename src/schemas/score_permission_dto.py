from pydantic import BaseModel


class PermissionChangeRequest(BaseModel):
    permission: str
    reason: str | None = None
