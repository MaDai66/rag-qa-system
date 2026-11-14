from sqlalchemy import Column, DateTime, SmallInteger, String, text
from sqlalchemy.ext.declarative import declarative_base

Base = declarative_base()

class User(Base):
    __tablename__ = 'user'
    id = Column(String, primary_key=True, index=True)
    name = Column(String)
    username = Column(String(64))
    password_hash = Column(String(100))
    role = Column(String(16), nullable=False, server_default=text("'member'"))
    status = Column(SmallInteger, nullable=False, server_default=text("1"))
    create_time = Column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    