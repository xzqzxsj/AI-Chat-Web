"""把用户上传文件的原始字节暂存在本地磁盘，管理原始字节的本地保存、读取和清理。

原始字节不常驻内存：写进 UPLOAD_DIR，聊天时按 file_id 读回来再重传到沙箱。
目录里的文件只是当前进程的临时数据——解析结果（RuntimeState.uploaded_files）
只在内存里，进程一重启文件就用不到了，所以启动时整目录清空。
文件解析结果和元数据则由其他模块管理。
"""

import logging
from pathlib import Path
from typing import Optional

from .config import UPLOAD_DIR

logger = logging.getLogger(__name__)

_SUFFIX = ".bin"   # 磁盘缓存统一使用 .bin 后缀


def _path(file_id: str) -> Path:
    """file_id 由 app/api/files.py 生成；把 file_id 转成本地文件路径，并做简单 id 校验。"""
    if not file_id or "/" in file_id or "\\" in file_id or ".." in file_id:
        raise ValueError(f"非法 file_id: {file_id!r}")
    return UPLOAD_DIR / f"{file_id}{_SUFFIX}"


def save_upload(file_id: str, content: bytes) -> Path:
    """写入上传字节并返回写入的磁盘路径。写失败直接抛出，由调用方转成 500。"""
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)  # 创建上传目录；目录已存在时不会报错
    path = _path(file_id)  # 通过 _path() 得到目标路径
    path.write_bytes(content)  # 将 content 字节写到磁盘路径文件
    return path


def load_upload(file_id: str) -> Optional[bytes]:
    """读回上传字节；文件不存在或读失败返回 None（调用方按“没有缓存”处理）。"""
    try:
        return _path(file_id).read_bytes()
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        logger.warning(f"Uploads: read failed for {file_id}: {e}")
        return None


def reset_uploads() -> None:
    """应用启动时清空目录：上一轮进程留下的字节已经没有任何元数据能解释它。"""
    if not UPLOAD_DIR.exists():
        return
    removed = 0
    # 查找符合 *.bin 的文件并逐个删除
    # 项目把这类文件视为上次进程的临时缓存，因为对应的内存元数据重启后已丢失。
    for path in UPLOAD_DIR.glob(f"*{_SUFFIX}"): 
        try:
            path.unlink()
            removed += 1
        except OSError as e:
            logger.warning(f"Uploads: failed to remove {path.name}: {e}")
    if removed:
        logger.info(f"Uploads: cleared {removed} stale file(s) under {UPLOAD_DIR}")
