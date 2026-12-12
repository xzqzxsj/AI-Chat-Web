"""文件上传接口。"""

import asyncio
import logging
import uuid
import io
from urllib.parse import quote
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response
import pandas as pd
from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from ..core.files import FileHandler
from ..core.uploads import load_upload, save_upload
from ..sandbox import ensure_user_dir, get_sandbox_backend
from ..schemas.chat import FileAnalysisResponse
from .deps import RuntimeState, get_runtime

logger = logging.getLogger(__name__)
router = APIRouter()


def _owned_file(rt: RuntimeState, file_id: str, user_id: str):
    parsed = rt.uploaded_files.get(file_id)
    if parsed is None or rt.uploaded_file_owners.get(file_id) != user_id:
        raise HTTPException(status_code=404, detail="文件不存在或已不可用")
    content = load_upload(file_id)
    if content is None:
        raise HTTPException(status_code=404, detail="文件不存在或已不可用")
    return parsed, content


@router.get("/files/{file_id}/view")
async def get_file_view(file_id: str, user_id: str = Query(..., min_length=1), rt: RuntimeState = Depends(get_runtime)):
    """为浏览器内查看器提供表格/DOCX结构化数据；不改变已保存的原文件。"""
    parsed, content = await asyncio.to_thread(_owned_file, rt, file_id, user_id)
    if parsed.file_type in {"xlsx", "xls"}:
        sheets = []
        workbook = pd.ExcelFile(io.BytesIO(content), engine="xlrd" if parsed.file_type == "xls" else "openpyxl")
        for name in workbook.sheet_names:
            frame = workbook.parse(name, header=None, dtype=object)
            frame = frame.astype(object).where(pd.notna(frame), None)
            sheets.append({"name": name, "rows": [[str(value) if value is not None else "" for value in row] for row in frame.values.tolist()]})
        return {"file_type": parsed.file_type, "sheets": sheets}
    if parsed.file_type == "docx":
        document = Document(io.BytesIO(content))
        blocks = []
        for child in document.element.body.iterchildren():
            if child.tag.endswith("}p"):
                paragraph = Paragraph(child, document)
                if paragraph.text.strip():
                    blocks.append({"type": "paragraph", "text": paragraph.text, "style": paragraph.style.name if paragraph.style else ""})
            elif child.tag.endswith("}tbl"):
                table = Table(child, document)
                blocks.append({"type": "table", "rows": [[cell.text for cell in row.cells] for row in table.rows]})
        return {"file_type": "docx", "blocks": blocks}
    if parsed.file_type in {"csv", "tsv", "txt"}:
        return {"file_type": parsed.file_type, "text": content.decode("utf-8", errors="replace")}
    if parsed.file_type == "pdf":
        return {"file_type": "pdf"}
    raise HTTPException(status_code=415, detail="该格式暂不支持侧栏阅读")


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
    parsed, content = await asyncio.to_thread(_owned_file, rt, file_id, user_id)
    media_types = {"csv": "text/csv; charset=utf-8", "tsv": "text/tab-separated-values; charset=utf-8", "txt": "text/plain; charset=utf-8", "pdf": "application/pdf"}
    media_type = media_types.get(parsed.file_type, "application/octet-stream")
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
