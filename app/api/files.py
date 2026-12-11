"""文件上传接口。"""

import asyncio
import logging
import uuid
from urllib.parse import quote
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response
from ..core.files import FileHandler
from ..core.uploads import load_upload, save_upload
from ..sandbox import ensure_user_dir, get_sandbox_backend
from ..schemas.chat import FileAnalysisResponse
from .deps import RuntimeState, get_runtime

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/files")
async def list_files(user_id: str = Query(..., min_length=1), rt: RuntimeState = Depends(get_runtime)):
    """列出当前运行期仍可访问的原始上传文件。"""
    return [
        {"file_id": file_id, "filename": parsed.filename, "file_type": parsed.file_type}
        for file_id, parsed in rt.uploaded_files.items()
        if rt.uploaded_file_owners.get(file_id) == user_id
    ]


@router.get("/files/{file_id}/content")
async def get_file_content(file_id: str, user_id: str = Query(..., min_length=1), rt: RuntimeState = Depends(get_runtime)):
    """直接返回上传文件的原始字节，不做解析或格式转换。"""
    parsed = rt.uploaded_files.get(file_id)
    if parsed is None or rt.uploaded_file_owners.get(file_id) != user_id:
        raise HTTPException(status_code=404, detail="文件不存在或应用已重启")
    content = await asyncio.to_thread(load_upload, file_id)
    if content is None:
        raise HTTPException(status_code=404, detail="文件内容不可用")
    media_type = "text/plain; charset=utf-8" if parsed.file_type in {"csv", "tsv", "txt"} else "application/octet-stream"
    filename = quote(parsed.filename, safe="")
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f"inline; filename*=UTF-8''{filename}", "X-Content-Type-Options": "nosniff"},
    )


def _sync_upload_file(
    rt: RuntimeState, file_id: str, filename: str, content: bytes, user_id: str
) -> FileAnalysisResponse:
    try:
        # 解析文件
        parsed = FileHandler.parse(filename, content)
        # 落盘，把原始字节保存到本地
        save_upload(file_id, content)
        # 将解析结果登记到 rt
        rt.uploaded_files[file_id] = parsed
        rt.uploaded_file_owners[file_id] = user_id

        # 文件上传到沙箱当前用户自己的目录中
        sandbox_path = f"{ensure_user_dir(user_id)}/{file_id}_{filename}"
        resp = get_sandbox_backend().upload_files([(sandbox_path, content)])[0]
        if resp.error:
            raise RuntimeError(f"上传文件到沙箱失败: {sandbox_path} ({resp.error})")
        logger.info(f"Uploaded file to sandbox: {sandbox_path}")

        # 返回 file_id、文件类型、行数、列名和预览等信息
        return FileAnalysisResponse(
            file_id=file_id,
            filename=parsed.filename,
            file_type=parsed.file_type,
            row_count=parsed.row_count,
            columns=parsed.columns,
            preview=parsed.preview,
            analysis_type="llm_direct" if parsed.is_small else "code_execution",
        )
    except Exception as e:
        logger.error(f"File upload error: {e}", exc_info=True)
        raise


@router.post("/files/upload", response_model=FileAnalysisResponse)
async def upload_file(
    file: UploadFile = File(...),
    user_id: str = "local-user",
    rt: RuntimeState = Depends(get_runtime),
):
    """
    解析文件，保存原始字节和解析结果，并将文件上传到对应用户的沙箱目录。
    """
    if not rt.agent:
        raise HTTPException(status_code=500, detail="Agent not initialized")
    try:
        content = await file.read()  # 读取上传内容的字节
        file_id = f"file_{uuid.uuid4().hex[:12]}"  # 用 UUID 生成 file_id
        # 把解析和沙箱上传等同步工作交给 asyncio.to_thread() 在线程池执行
        result = await asyncio.wait_for(
            asyncio.to_thread(
                _sync_upload_file, rt, file_id, file.filename, content, user_id
            ),
            timeout=30.0
        )
        return result
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="文件处理超时")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=str(e))
