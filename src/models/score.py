"""成绩模块数据模型（与 migrations/0002、0003 实际结构一致）。

项目内每个模型文件各自声明 declarative_base()；本文件所有表共用同一个 Base，
因此 ForeignKey 用字符串也能在本文件 metadata 内解析。
本模块只读为主，写入走 scripts/import_scores.py（psycopg 直连）。
"""
from sqlalchemy import (
    BigInteger, Boolean, CHAR, CheckConstraint, Column, DateTime, ForeignKey,
    Integer, Numeric, SmallInteger, String, Text, text,
)
from sqlalchemy.ext.declarative import declarative_base

Base = declarative_base()


class ScoreStudent(Base):
    __tablename__ = "score_students"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    student_id = Column(String(32), nullable=False, unique=True)
    student_name = Column(String(64), nullable=False)
    major = Column(String(64))
    grade = Column(String(8))
    class_name = Column(String(64))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=text("now()"))


class ScoreSemester(Base):
    __tablename__ = "score_semesters"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    semester_code = Column(String(32), nullable=False, unique=True)
    semester_name = Column(String(64), nullable=False)
    academic_year = Column(String(16), nullable=False)
    semester_number = Column(SmallInteger, nullable=False)
    assessment_time = Column(String(64))
    status = Column(String(16), nullable=False, server_default=text("'active'"))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=text("now()"))

    __table_args__ = (
        CheckConstraint("semester_number IN (1, 2)", name="ck_score_semesters_number"),
    )


class ScoreImportBatch(Base):
    __tablename__ = "score_import_batches"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    batch_code = Column(String(64), nullable=False, unique=True)
    source_manifest_hash = Column(CHAR(64), nullable=False)
    source_record_count = Column(Integer, nullable=False)
    imported_record_count = Column(Integer, nullable=False, server_default=text("0"))
    failed_record_count = Column(Integer, nullable=False, server_default=text("0"))
    status = Column(String(16), nullable=False)
    created_by = Column(String(32), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=text("now()"))


class ScoreRecord(Base):
    __tablename__ = "score_records"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    student_id = Column(String(32), ForeignKey("score_students.student_id", ondelete="CASCADE"),
                        nullable=False)
    semester_id = Column(BigInteger, ForeignKey("score_semesters.id"), nullable=False)
    source_version = Column(String(32), nullable=False, server_default=text("'default'"))
    version_status = Column(String(16), nullable=False, server_default=text("'approved'"))
    rank_raw = Column(Integer)                 # Excel 原始名次，永不覆盖
    class_name_snapshot = Column(String(64))
    major_snapshot = Column(String(64))
    grade_snapshot = Column(String(8))
    de_base = Column(Numeric(8, 2))
    de_bonus = Column(Numeric(8, 2))
    de_penalty = Column(Numeric(8, 2))
    de_total = Column(Numeric(8, 2))
    de_weighted = Column(Numeric(8, 2))
    gpa = Column(Numeric(6, 3))
    gpa_100 = Column(Numeric(8, 2))
    zhi_weighted = Column(Numeric(8, 2))
    ti_base = Column(Numeric(8, 2))
    ti_weighted = Column(Numeric(8, 2))
    lao_base = Column(Numeric(8, 2))
    lao_weighted = Column(Numeric(8, 2))
    mei_base = Column(Numeric(8, 2))
    mei_weighted = Column(Numeric(8, 2))
    extra = Column(Numeric(8, 2))
    total_score = Column(Numeric(8, 2))
    makeup_count = Column(Integer)
    scholarship = Column(String(64))
    prev_gpa = Column(Numeric(6, 3))
    gpa_delta = Column(Numeric(6, 3))
    progress_scholarship = Column(String(64))
    enlist_date = Column(String(32))
    remark = Column(Text)
    source_file = Column(String(255), nullable=False)
    source_sheet = Column(String(64), nullable=False)
    source_row = Column(Integer, nullable=False)
    source_sha256 = Column(CHAR(64), nullable=False)
    import_batch_id = Column(BigInteger, ForeignKey("score_import_batches.id"))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=text("now()"))

    __table_args__ = (
        CheckConstraint("version_status IN ('approved', 'deprecated')",
                        name="ck_score_records_version_status"),
    )


class ScoreAccess(Base):
    __tablename__ = "score_access"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(String, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, unique=True)
    granted_by = Column(String, nullable=False)
    granted_at = Column(DateTime(timezone=True), nullable=False, server_default=text("now()"))


class ScoreAccessAudit(Base):
    __tablename__ = "score_access_audit"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(String(64), nullable=False)
    action = Column(String(16), nullable=False)
    query_type = Column(String(32), nullable=False)
    query_scope = Column(String(128))
    result_count = Column(Integer, nullable=False, server_default=text("0"))
    success = Column(Boolean, nullable=False, server_default=text("true"))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=text("now()"))


class ScoreMajorMapping(Base):
    __tablename__ = "score_major_mappings"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    raw_major = Column(String(64), nullable=False, unique=True)
    canonical_major = Column(String(64), nullable=False)
    status = Column(String(16), nullable=False, server_default=text("'pending'"))
    remark = Column(String(255))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=text("now()"))

    __table_args__ = (
        CheckConstraint("status IN ('pending', 'approved', 'rejected')",
                        name="ck_score_major_status"),
    )
