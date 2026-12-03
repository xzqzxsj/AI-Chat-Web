"""chat_threads 表的数据访问层。

负责准备会话列表所需的元数据，并提供增删改查等功能。
会话的权威状态仍保存在 LangGraph 的 checkpoint 里。
chat_threads 表保存的是列表页需要的信息，例如会话归属、标题、预览和更新时间。
让列表接口用一条带索引的 SQL 就能取全，而不是扫 checkpoint 再逐个 get_state。

写入时机：每次聊天请求进来时 upsert 一次（标题只在首次写入时定），回答结束时
更新一次预览。读取时机：GET /api/threads。
"""

import logging
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from .base import init_db, session_scope
from .models import ChatThread

logger = logging.getLogger(__name__)

# 默认每页最多取 20 条，接口传入的数量会限制在 1 到 100 之间。
# 标题和预览分别最多保留 60、140 个字符
TABLE = "chat_threads"
DEFAULT_LIMIT = 20
MAX_LIMIT = 100
TITLE_LIMIT = 60
PREVIEW_LIMIT = 140

# ChatThread 对应的 SQLAlchemy 表对象
_chat_threads = ChatThread.__table__

_CLEAN_PATTERNS = (
    (re.compile(r"```.*?```", re.S), " "),
    (re.compile(r"`([^`]*)`"), r"\1"),
    (re.compile(r"!?\[([^\]]*)\]\([^)]*\)"), r"\1"),
    (re.compile(r"^\s{0,3}#{1,6}\s*", re.M), ""),
    (re.compile(r"^\s{0,3}>\s?", re.M), ""),
    (re.compile(r"[*_~#>|]+"), " "),
    (re.compile(r"\s+"), " "),
)


def ensure_schema() -> None:
    """幂等建表 + 建索引（SQLAlchemy metadata.create_all）。"""
    init_db()


def clean_text(text: Optional[str]) -> str:
    """去掉 Markdown 记号，压成一行。"""
    value = str(text or "")
    for pattern, replacement in _CLEAN_PATTERNS:
        value = pattern.sub(replacement, value)
    return value.strip()


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def derive_title(text: Optional[str]) -> Optional[str]:
    cleaned = clean_text(text)
    return _clip(cleaned, TITLE_LIMIT) if cleaned else None


def derive_preview(text: Optional[str]) -> Optional[str]:
    cleaned = clean_text(text)
    return _clip(cleaned, PREVIEW_LIMIT) if cleaned else None


def _thread_dict(row: ChatThread) -> Dict[str, Any]:
    return {
        "thread_id": row.thread_id,
        "title": row.title,
        "preview": row.preview,
        "message_count": row.message_count or 0,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }

# ======== 一系列数据库操作 ========
def upsert_thread(
    thread_id: str,
    user_id: str,
    title: Optional[str] = None,
    preview: Optional[str] = None,
) -> None:
    """每收到一条用户消息调用一次：刷新时间、轮次数，首次写入标题和预览。"""
    stmt = pg_insert(_chat_threads).values(  # 向 chat_threads 表插入数据
        thread_id=thread_id,
        user_id=user_id,
        title=title,
        preview=preview,
        message_count=1,  # 新会话的计数从 1 开始
    )
    # 检查冲突
    stmt = stmt.on_conflict_do_update(
        # index_elements 指定：如果插入时 thread_id 已经存在，就执行 set_ 中的更新操作。
        index_elements=[_chat_threads.c.thread_id],
        set_={
            "updated_at": func.now(),
            "message_count": _chat_threads.c.message_count + 1,
            "title": func.coalesce(_chat_threads.c.title, stmt.excluded.title), # coalesce(a, b) 返回第一个非空值
            "preview": func.coalesce(stmt.excluded.preview, _chat_threads.c.preview),
        },
    )
    # 创建数据库会话并管理事务
    with session_scope() as session:
        session.execute(stmt)


def update_preview(thread_id: str, preview: Optional[str]) -> None:
    """更新 preview"""
    if not preview:
        return
    with session_scope() as session:
        session.execute(
            update(ChatThread)
            .where(ChatThread.thread_id == thread_id)
            .values(preview=preview, updated_at=func.now())
        )


def rename_thread(thread_id: str, title: str) -> bool:
    """更新指定会话的标题"""
    cleaned = derive_title(title)
    if not cleaned:
        return False
    with session_scope() as session:
        result = session.execute(
            update(ChatThread).where(ChatThread.thread_id == thread_id).values(title=cleaned)
        )
        # result.rowcount 表示数据库报告的受影响行数
        # 大于 0 表示至少匹配并更新了一行
        return (result.rowcount or 0) > 0


def delete_thread(thread_id: str) -> bool:
    """删除指定会话"""
    with session_scope() as session:
        result = session.execute(delete(ChatThread).where(ChatThread.thread_id == thread_id))
        return (result.rowcount or 0) > 0


def get_thread(thread_id: str) -> Optional[Dict[str, Any]]:
    """取得指定对话"""
    with session_scope() as session:
        row = session.get(ChatThread, thread_id)
        return _thread_dict(row) if row else None


def get_thread_owner(thread_id: str) -> Optional[str]:
    """返回会话归属的 user_id；会话不存在时返回 None（视作新会话）。"""
    with session_scope() as session:
        row = session.get(ChatThread, thread_id)
        return row.user_id if row else None


def list_threads(
    user_id: str,
    q: Optional[str] = None,  # 可选关键词，在标题和预览中搜索
    cursor: Optional[str] = None,
    limit: int = DEFAULT_LIMIT,  # 每页条数，默认 20
    start_id: Optional[str] = None,  # 可选的起始会话 ID。函数会先查询这条会话，再从它的位置继续翻页
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """用来查询指定用户的会话列表，支持关键词搜索和分页。
    
    它从 chat_threads 表读取的是会话目录信息，比如标题、预览和更新时间，不是完整聊天消息。
    函数返回一个二元组：(items, next_cursor) 
    items：当前页的会话列表，每条会话会转换成字典。
    next_cursor：下一页的游标；没有下一页时为 None。
    """
    try:
        size = int(limit)
    except (TypeError, ValueError):
        size = DEFAULT_LIMIT
    size = max(1, min(size, MAX_LIMIT))

    conditions = [ChatThread.user_id == user_id]
    if q:
        like = f"%{q}%"
        conditions.append(or_(ChatThread.title.ilike(like), ChatThread.preview.ilike(like)))
    if cursor and not start_id:
        decoded = _decode_cursor(cursor)
        if decoded:
            cursor_ts, cursor_id = decoded
            # 与 (updated_at, thread_id) < (cursor_ts, cursor_id) 等价
            conditions.append(
                or_(
                    ChatThread.updated_at < cursor_ts,
                    and_(
                        ChatThread.updated_at == cursor_ts,
                        ChatThread.thread_id < cursor_id,
                    ),
                )
            )

    with session_scope() as session:
        if start_id:
            anchor = session.get(ChatThread, start_id)
            if anchor is None or anchor.user_id != user_id:
                return [], None
            conditions.append(
                or_(
                    ChatThread.updated_at < anchor.updated_at,
                    and_(
                        ChatThread.updated_at == anchor.updated_at,
                        ChatThread.thread_id < anchor.thread_id,
                    ),
                )
            )

        stmt = (
            select(ChatThread)
            .where(*conditions)
            .order_by(ChatThread.updated_at.desc(), ChatThread.thread_id.desc())
            .limit(size + 1)
        )
        rows = list(session.scalars(stmt))

    has_more = len(rows) > size
    page = rows[:size]
    next_cursor = None
    if has_more and page:
        last = page[-1]
        next_cursor = _encode_cursor(last.updated_at, last.thread_id)
    return [_thread_dict(row) for row in page], next_cursor


def _encode_cursor(updated_at: datetime, thread_id: str) -> str:
    return f"{updated_at.isoformat()}|{thread_id}"


def _decode_cursor(cursor: str) -> Optional[Tuple[datetime, str]]:
    raw = str(cursor or "")
    if "|" not in raw:
        return None
    ts, thread_id = raw.split("|", 1)
    if not ts or not thread_id:
        return None
    try:
        return datetime.fromisoformat(ts), thread_id
    except ValueError:
        return None

