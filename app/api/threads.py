"""提供读取聊天历史、列出会话、重命名会话、删除会话的 API"""

import asyncio
import logging
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from ..core.conversation import get_messages_from_state
from ..db import threads as thread_repo
from ..schemas.chat import (
    ChatHistoryResponse,
    MessageItem,
    ThreadInfo,
    ThreadListResponse,
    ThreadRenameRequest,
)
from .deps import RuntimeState, get_runtime

logger = logging.getLogger(__name__)
router = APIRouter()


async def _get_history(rt: RuntimeState, thread_id: str) -> ChatHistoryResponse:
    """返回指定会话的聊天历史"""
    try:
        config = {"configurable": {"thread_id": thread_id}}
        # LangGraph 会根据 thread_id 找到对应的 checkpoint，并从中恢复图状态
        snapshot = await rt.agent.aget_state(config)  # 通过 Agent 的异步状态读取接口获取这条会话的当前状态
        messages: List[MessageItem] = []
        if snapshot and snapshot.values:
            messages = get_messages_from_state(snapshot.values)
        return ChatHistoryResponse(thread_id=thread_id, messages=messages)
    except Exception as e:
        logger.error(f"Get history error: {e}", exc_info=True)
        return ChatHistoryResponse(thread_id=thread_id, messages=[])


def _sync_list_threads(
    user_id: str,
    q: Optional[str] = None,
    cursor: Optional[str] = None,
    limit: int = thread_repo.DEFAULT_LIMIT,
    start_id: Optional[str] = None,
) -> ThreadListResponse:
    """会话列表：只查当前用户自己的会话，一条 SQL 拿到一页。"""
    try:
        rows, next_cursor = thread_repo.list_threads(
            user_id=user_id, q=q, cursor=cursor, limit=limit, start_id=start_id
        )
    except Exception as e:
        logger.error(f"List threads error: {e}", exc_info=True)
        return ThreadListResponse(items=[], next_cursor=None)

    items = [
        ThreadInfo(
            thread_id=row["thread_id"],
            title=row.get("title"),
            preview=row.get("preview"),
            message_count=row.get("message_count") or 0,
            created_at=row.get("created_at"),
            updated_at=row.get("updated_at"),
        )
        for row in rows
    ]
    return ThreadListResponse(items=items, next_cursor=next_cursor)


def _ensure_thread_owner(thread_id: str, user_id: str) -> None:
    """归属校验：别人的会话一律按「不存在」处理，避免泄露该会话存在。

    元数据表里查不到时视作新会话放行（与聊天接口一致）：新会话在收到第一条
    消息前还没有 chat_threads 记录，历史为空。
    """
    try:
        owner = thread_repo.get_thread_owner(thread_id)
    except Exception as e:
        logger.error(f"Thread ownership check failed ({thread_id}): {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="会话归属校验失败")
    if owner is not None and owner != user_id:
        raise HTTPException(status_code=404, detail="会话不存在")


def _thread_info_or_404(thread_id: str) -> ThreadInfo:
    """返回会话信息，查不到时抛 404"""
    row = thread_repo.get_thread(thread_id)
    if not row:
        raise HTTPException(status_code=404, detail="会话不存在")
    return ThreadInfo(
        thread_id=row["thread_id"],
        title=row.get("title"),
        preview=row.get("preview"),
        message_count=row.get("message_count") or 0,
        created_at=row.get("created_at"),
        updated_at=row.get("updated_at"),
    )


async def _delete_thread(rt: RuntimeState, thread_id: str):
    """删除 chat_threads 数据及 LangGraph checkpoint"""
    try:
        await asyncio.to_thread(thread_repo.delete_thread, thread_id)
    except Exception as e:
        logger.warning(f"Failed to delete thread metadata ({thread_id}): {e}")
    # AsyncPostgresSaver.adelete_thread 接收的是 thread_id 字符串。
    await rt.checkpointer.adelete_thread(thread_id)

# ======== 提供四类接口 ========
@router.get("/history/{thread_id}", response_model=ChatHistoryResponse)
async def get_history(
    thread_id: str,
    user_id: str = Query(..., min_length=1, description="当前用户标识"),
    rt: RuntimeState = Depends(get_runtime),
):
    """返回某一会话的聊天历史"""
    await asyncio.to_thread(_ensure_thread_owner, thread_id, user_id)
    return await _get_history(rt, thread_id)


@router.get("/threads", response_model=ThreadListResponse)
async def list_threads(
    user_id: str = Query(..., min_length=1, description="当前用户标识"),
    q: Optional[str] = None,
    cursor: Optional[str] = None,
    start_id: Optional[str] = None,
    limit: int = thread_repo.DEFAULT_LIMIT,
):
    """查询当前用户的会话列表，支持搜索和游标分页"""
    return await asyncio.to_thread(_sync_list_threads, user_id, q, cursor, limit, start_id)


@router.patch("/threads/{thread_id}", response_model=ThreadInfo)
async def rename_thread(
    thread_id: str,
    payload: ThreadRenameRequest,
    user_id: str = Query(..., min_length=1, description="当前用户标识"),
):
    """重命名会话"""
    await asyncio.to_thread(_ensure_thread_owner, thread_id, user_id)
    renamed = await asyncio.to_thread(thread_repo.rename_thread, thread_id, payload.title)
    if not renamed:
        raise HTTPException(status_code=404, detail="会话不存在或标题为空")
    return await asyncio.to_thread(_thread_info_or_404, thread_id)


@router.delete("/threads/{thread_id}")
async def delete_thread(
    thread_id: str,
    user_id: str = Query(..., min_length=1, description="当前用户标识"),
    rt: RuntimeState = Depends(get_runtime),
):
    """删除 chat_threads 表数据及 LangGraph checkpoint"""
    await asyncio.to_thread(_ensure_thread_owner, thread_id, user_id)
    await _delete_thread(rt, thread_id)
    return {"status": "ok"}
