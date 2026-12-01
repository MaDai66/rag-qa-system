from pydantic import BaseModel


class CreateStudentAccountRequest(BaseModel):
    student_id: str
