"""沙箱文件下载与状态接口。

沙箱内的读写/执行由 Agent 在进程内直接走后端，不经过 HTTP。
这里只保留模型工具给不了的两件事：把沙箱里的产物取出来给浏览器，以及报告沙箱是否可用。
"""

import asyncio
import logging
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from ..sandbox import get_sandbox_backend

logger = logging.getLogger(__name__)
router = APIRouter()


def _sync_download_sandbox_file(path: str) -> Optional[bytes]: 
    """从沙箱下载指定路径的文件内容，返回字节内容或 None"""
    try:
        backend = get_sandbox_backend()
        if backend is None:
            logger.warning(f"Download: sandbox unavailable, path={path}")
            return None
        resp = backend.download_files([path])[0]
        if resp.error:
            logger.warning(f"Download: sandbox returned error for path={path}: {resp.error}")
            return None
        if resp.content is None:
            logger.warning(f"Download: sandbox returned None content for path={path}")
            return None
        logger.info(f"Download: success, path={path}, size={len(resp.content)} bytes")
        return resp.content
    except Exception as e:
        logger.error(f"Download: exception for path={path}: {e}", exc_info=True)
        return None


@router.get("/sandbox/download")
async def sandbox_download(path: str):
    """从沙箱取回指定文件并以附件形式返回"""
    content = await asyncio.to_thread(_sync_download_sandbox_file, path)
    if content is None:
        raise HTTPException(status_code=404, detail="File not found or sandbox unavailable")
    filename = path.split("/")[-1]
    return Response(
        content=content,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"}
        # 让浏览器将响应作为附件下载
    )


@router.get("/sandbox/status")
async def sandbox_status():
    """返回当前沙箱后端是否存在"""
    return {"available": get_sandbox_backend() is not None}
