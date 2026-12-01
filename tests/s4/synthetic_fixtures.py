"""独立的 S4 API 测试数据，只清理当前用例创建的记录。"""

import secrets
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass

from sqlalchemy import text

from src.core import auth_config


@dataclass(frozen=True)
class Fixtures:
    admin: str
    member: str
    student: str
    other_student: str
    semester: str
    major: str
    mapping_id: int | None


@asynccontextmanager
async def synthetic_fixtures(maker, *, scores=False, mapping=False):
    run = uuid.uuid4().hex
    admin, member = (str(uuid.uuid4()) for _ in range(2))
    student, other = f"s4_a_{run[:20]}", f"s4_b_{run[:20]}"
    year = 4000 + secrets.randbelow(5000)
    semester = f"{year}-{year + 1}-1"
    major = f"s4_synthetic_{run}"
    mapping_id = None
    semester_id = None
    async with maker.begin() as db:
        await db.execute(text(
            'INSERT INTO "user" (id, name, role) VALUES '
            "(:admin, 'S4 synthetic administrator', 'admin'), "
            "(:member, 'S4 synthetic member', 'member')"
        ), {"admin": admin, "member": member})
        if scores:
            await db.execute(text(
                "INSERT INTO score_students (student_id, student_name, major, grade) "
                "VALUES (:student, '虚构甲', :major, '2099'), (:other, '虚构乙', :major, '2099')"
            ), {"student": student, "other": other, "major": major})
            semester_id = (await db.execute(text(
                "INSERT INTO score_semesters (semester_code, semester_name, academic_year, semester_number) "
                "VALUES (:code, 'S4 synthetic semester', :year, 1) RETURNING id"
            ), {"code": semester, "year": f"{year}-{year + 1}"})).scalar_one()
            await db.execute(text(
                "INSERT INTO score_records (student_id, semester_id, rank_raw, major_snapshot, "
                "grade_snapshot, gpa, total_score, source_file, source_sheet, source_row, source_sha256) "
                "VALUES (:student, :semester, 1, :major, '2099', 3.8, 89, 'synthetic', 'S4', 1, repeat('0', 64)), "
                "(:other, :semester, 2, :major, '2099', 3.4, 84, 'synthetic', 'S4', 2, repeat('0', 64))"
            ), {"student": student, "other": other, "semester": semester_id, "major": major})
            await db.execute(text(
                "INSERT INTO score_student_bindings (user_id, student_id, created_by) "
                "VALUES (:member, :student, :admin)"
            ), {"member": member, "student": student, "admin": admin})
        if mapping:
            mapping_id = (await db.execute(text(
                "INSERT INTO score_major_mappings (raw_major, canonical_major, status) "
                "VALUES (:major, :canonical, 'pending') RETURNING id"
            ), {"major": major, "canonical": f"{major}_canonical"})).scalar_one()

    previous_secret = auth_config._secret
    auth_config._secret = secrets.token_bytes(32)
    try:
        yield Fixtures(admin, member, student, other, semester, major, mapping_id)
    finally:
        auth_config._secret = previous_secret
        async with maker.begin() as db:
            users = {"admin": admin, "member": member}
            for statement in (
                "DELETE FROM score_permission_audit WHERE operator_id = :admin AND target_user_id = :member",
                "DELETE FROM score_access_audit WHERE user_id IN (:admin, :member)",
                'DELETE FROM "user" WHERE id IN (:admin, :member)',
            ):
                await db.execute(text(statement), users)
            if semester_id is not None:
                await db.execute(text(
                    "DELETE FROM score_records WHERE semester_id = :id AND student_id IN (:student, :other)"
                ), {"id": semester_id, "student": student, "other": other})
                await db.execute(text("DELETE FROM score_semesters WHERE id = :id"), {"id": semester_id})
                await db.execute(text(
                    "DELETE FROM score_students WHERE student_id IN (:student, :other)"
                ), {"student": student, "other": other})
            if mapping_id is not None:
                await db.execute(text("DELETE FROM score_major_mappings WHERE id = :id"), {"id": mapping_id})
