from sqlalchemy import BigInteger, CheckConstraint, Column, DateTime, ForeignKey, String, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.declarative import declarative_base

from src.models.collection import Collection
from src.models.user import User

Base = declarative_base()


class UserCollection(Base):
    """用户—知识库授权关系（B1）。

    建表由 migrations/0001_create_user_collection.sql 负责，模型只供 ORM 查询。
    - user_id / collection_id 类型与现有 user.id（varchar）、collection.uuid（uuid）一致。
    - 两条外键 ON DELETE CASCADE：删用户或删知识库自动清理授权行。
    - uk_user_collection：同一 (user_id, collection_id) 只允许一条授权。
    - ck_user_collection_permission：数据库层限制合法取值；B1 API 只授予 read。
    """

    __tablename__ = "user_collection"
    __table_args__ = (
        UniqueConstraint("user_id", "collection_id", name="uk_user_collection"),
        CheckConstraint(
            "permission IN ('read', 'write', 'manage')",
            name="ck_user_collection_permission",
        ),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    # 用表对象引用而非字符串 "user.id"：项目每个模型文件各自建 declarative_base()，
    # 字符串外键只在本文件的 metadata 里解析，flush 时找不到表会抛 NoReferencedTableError。
    user_id = Column(String, ForeignKey(User.__table__.c.id, ondelete="CASCADE"), nullable=False)
    collection_id = Column(UUID, ForeignKey(Collection.__table__.c.uuid, ondelete="CASCADE"), nullable=False)
    permission = Column(String(16), nullable=False, server_default=text("'read'"))
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
