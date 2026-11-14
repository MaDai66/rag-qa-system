from pydantic import BaseModel


class UserDTO(BaseModel):
    id: str
    name: str
    role: str

    model_config = {
        'from_attributes': True
    }
