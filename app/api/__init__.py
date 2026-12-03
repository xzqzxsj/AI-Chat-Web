"""HTTP 接口层：按功能拆分的 router 汇总。"""

from fastapi import APIRouter

from . import chat, files, sandbox, threads

router = APIRouter()
router.include_router(chat.router)
router.include_router(files.router)
router.include_router(sandbox.router)
router.include_router(threads.router)

__all__ = ["router"]
