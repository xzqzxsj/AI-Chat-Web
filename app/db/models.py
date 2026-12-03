"""定义了一个 SQLAlchemy ORM 模型 ChatThread，对应数据库里的 chat_threads 表。

描述表有哪些列、每列是什么类型，以及表上有哪些索引（描述表结构）。
字段与现有数据库表保持一致（Text / Integer / TIMESTAMPTZ），这样对已有库执行
create_all 时只是空操作，不会改结构或丢数据。
"""

from datetime import datetime
from typing import Optional
from sqlalchemy import DateTime, Index, Integer, Text, func
from sqlalchemy.orm import Mapped, mapped_column
from .base import Base

# ChatThread 继承自 base.py 中的 Base，SQLAlchemy 会把它注册为 ORM 模型
class ChatThread(Base):
    __tablename__ = "chat_threads"   # 对应数据库表 chat_threads

    # Python 对象上的 thread_id 属性映射到数据库的文本列，并且该列是主键
    thread_id: Mapped[str] = mapped_column(Text, primary_key=True)  # 会话唯一标识
    user_id: Mapped[str] = mapped_column(Text, nullable=False)  # 会话归属哪个用户
    title: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # 会话标题
    preview: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # 会话内容摘要
    # 记录会话轮数
    message_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    # 会话创建时间
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # 会话最后更新时间
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # 按更新时间和会话 ID 索引 / 按用户、更新时间和会话 ID 索引
    __table_args__ = (
        Index("idx_chat_threads_updated", "updated_at", "thread_id"),
        Index("idx_chat_threads_user_updated", "user_id", "updated_at", "thread_id"),
    )

    def to_dict(self) -> dict:
        """把 ORM 对象转换成普通字典，便于交给 API 层或其他 Python 代码使用"""
        return {
            "thread_id": self.thread_id,
            "title": self.title,
            "preview": self.preview,
            "message_count": self.message_count or 0,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def __repr__(self) -> str:
        """定义对象的调试表示形式"""
        return f"<ChatThread {self.thread_id!r} user={self.user_id!r}>"
