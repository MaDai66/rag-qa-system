"""成绩 RBAC 数据结构（迁移 0010 / 0011）。

- score_student_bindings：user_id ↔ student_id 双向唯一绑定
- score_user_permissions：用户权限分配（六种固定权限码）
- score_permission_audit：权限 grant/revoke 操作审计（不设 target 外键，保留历史）

本文件每个模型共用同一个 Base；建表由 migrations 负责，模型只供 ORM 查询。
"""
from sqlalchemy import (
    BigInteger, CheckConstraint, Column, DateTime, ForeignKey, String,
    UniqueConstraint, text,
)
from sqlalchemy.ext.declarative import declarative_base

from src.models.score import ScoreStudent
from src.models.user import User

Base = declarative_base()

_PERMISSION_IN = (
    "'score:personal', 'score:gpa_trend', 'score:ranking_trend', "
    "'score:rankings', 'score:stats', 'score:cross_student'"
)


class ScoreStudentBinding(Base):
    __tablename__ = "score_student_bindings"
    __table_args__ = (
        UniqueConstraint("user_id", name="uk_score_binding_user"),
        UniqueConstraint("student_id", name="uk_score_binding_student"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(
        String, ForeignKey(User.__table__.c.id, ondelete="CASCADE"), nullable=False)
    student_id = Column(
        String(32),
        ForeignKey(ScoreStudent.__table__.c.student_id, ondelete="RESTRICT"),
        nullable=False,
    )
    created_by = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=text("now()"))


class ScoreUserPermission(Base):
    __tablename__ = "score_user_permissions"
    __table_args__ = (
        UniqueConstraint("user_id", "permission", name="uk_score_user_perm"),
        CheckConstraint(
            f"permission IN ({_PERMISSION_IN})", name="ck_score_user_perm_code"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(
        String, ForeignKey(User.__table__.c.id, ondelete="CASCADE"), nullable=False)
    permission = Column(String(32), nullable=False)
    granted_by = Column(String(64), nullable=False)
    granted_at = Column(DateTime(timezone=True), nullable=False, server_default=text("now()"))


class ScorePermissionAudit(Base):
    __tablename__ = "score_permission_audit"
    __table_args__ = (
        CheckConstraint("action IN ('grant', 'revoke')", name="ck_score_perm_audit_action"),
        CheckConstraint(
            f"permission IN ({_PERMISSION_IN})", name="ck_score_perm_audit_code"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    target_user_id = Column(String(64), nullable=False)
    permission = Column(String(32), nullable=False)
    action = Column(String(16), nullable=False)
    operator_id = Column(String(64), nullable=False)
    reason = Column(String(255))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
