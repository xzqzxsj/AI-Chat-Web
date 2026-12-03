"""使用 SQLAlchemy 操作 PostgreSQL 的基础设施。

主要负责：准备数据库引擎、创建会话、定义 ORM 模型基类，以及提供建表和释放连接池的函数。
应用自己的表（chat_threads）通过这里管理；LangGraph 的 checkpoint/store 仍由库
自己的 AsyncPostgresSaver / AsyncPostgresStore 管理。
"""
import logging
from contextlib import contextmanager
from typing import Iterator
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from ..core.config import DB_URI


logger = logging.getLogger(__name__)


def _sqlalchemy_url(uri: str) -> str:
    """把常见的 PostgreSQL URL 转换成 SQLAlchemy 配合 psycopg 3 使用的格式。"""
    url = str(uri or "").strip()
    if url.startswith("postgresql+"):
        return url
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://"):]
    return url

# SQLAlchemy 与数据库之间的连接管理对象，维护连接池
engine = create_engine(
    _sqlalchemy_url(DB_URI),
    pool_pre_ping=True,  # 使用池中连接前先检查连接是否仍有效
    pool_size=5,  # 连接池正常维持最多 5 条连接
    max_overflow=5,  # 负载较高时允许额外临时创建最多 5 条连接
    pool_recycle=1800,  # 连接使用 1800 秒后回收，避免长期闲置连接失效
    future=True)

# SessionLocal 是一个会话工厂。调用它会创建一个数据库会话。
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, class_=Session)


# 项目中的所有 ORM 模型继承 Base。
# SQLAlchemy 会通过它收集表结构元数据。之后 Base.metadata.create_all(...) 能据此创建已注册的表。
class Base(DeclarativeBase):
    """所有 ORM 模型的基类。"""


@contextmanager
def session_scope() -> Iterator[Session]:
    """用 with 管理一个数据库会话：正常结束时提交，异常回滚，最后关闭。"""
    session = SessionLocal()  # 创建一个会话
    try:
        yield session  # 把 session 会话交给 with ... as ... 后面的代码块
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()

def init_db() -> None:
    """建表（幂等）。"""
    # 导入项目定义的 ORM 模型，然后让 SQLAlchemy 在数据库中创建缺失的表
    from . import models  
    Base.metadata.create_all(bind=engine) # 导入 ORM 模型时会注册到 Base.metadata 中
    logger.info("SQLAlchemy schema ensured: %s", ", ".join(sorted(Base.metadata.tables)))


def dispose_engine() -> None:
    """进程退出时释放连接池。"""
    engine.dispose()
