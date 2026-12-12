"""用于解析 Excel/CSV 文件并将其准备好以供分析的文件处理程序。

提供智能路由功能：小文件将直接进行解析，其内容将以文本形式返回供 LLM 分析；
大文件则上传至沙箱，在沙箱中，Agent 会自行编写并执行分析代码。
"""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass
from typing import Optional

import pandas as pd
import fitz
from docx import Document

logger = logging.getLogger(__name__)

CONTENT_THRESHOLD = 50_000


@dataclass
class ParsedFile:
    filename: str
    file_type: str
    row_count: int
    columns: list[str]
    preview: str
    is_small: bool
    full_content: Optional[str] = None


class FileHandler:
    """Handles file parsing and preparation for AI analysis."""

    # 支持的扩展名
    SUPPORTED_EXTENSIONS = {".csv", ".xlsx", ".xls", ".tsv", ".txt", ".docx", ".pdf"}

    @staticmethod
    def _detect_type(filename: str) -> Optional[str]:
        filename_lower = filename.lower()
        for ext in [".csv", ".tsv", ".txt", ".xlsx", ".xls", ".docx", ".pdf"]:
            if filename_lower.endswith(ext):
                return ext.lstrip(".")
        return None

    @staticmethod
    def _parse_csv(content: bytes, filename: str) -> pd.DataFrame:  # 解析 csv
        for encoding in ["utf-8", "gbk", "latin-1"]:
            try:
                df = pd.read_csv(io.BytesIO(content), encoding=encoding)
                return df
            except (UnicodeDecodeError, UnicodeError):
                continue
        return pd.read_csv(io.BytesIO(content), encoding="utf-8", errors="ignore")

    @staticmethod
    def _parse_excel(content: bytes, filename: str) -> dict[str, pd.DataFrame]:   # 解析工作簿全部工作表
        engine = "xlrd" if filename.lower().endswith(".xls") else "openpyxl"
        return pd.read_excel(io.BytesIO(content), sheet_name=None, engine=engine)

    @classmethod
    def parse(cls, filename: str, content: bytes) -> ParsedFile:
        """Parse a file and return structured data.

        Args:
            filename: Original filename with extension.
            content: Raw file content as bytes.

        Returns:
            ParsedFile with metadata and preview data.
        """
        file_type = cls._detect_type(filename)
        if file_type is None:
            raise ValueError(f"不支持的文件类型: {filename}。支持的类型: CSV, Excel (.xlsx/.xls), TSV, TXT, Word (.docx), PDF")

        try:
            if file_type in ("csv", "tsv", "txt"):
                df = cls._parse_csv(content, filename)
            elif file_type in ("xlsx", "xls"):
                sheets = cls._parse_excel(content, filename)
                total_rows = sum(len(df) for df in sheets.values())
                preview_parts = [f"文件: {filename}\n类型: {file_type}\n工作表数: {len(sheets)}\n工作表: {', '.join(sheets)}\n"]
                content_parts = []
                for sheet_name, sheet_df in sheets.items():
                    preview_parts.append(
                        f"\n【工作表：{sheet_name}】\n"
                        f"行数: {len(sheet_df)}\n列名: {list(sheet_df.columns)}\n"
                        f"前 5 行:\n{sheet_df.head(5).to_string(index=False)}"
                    )
                    content_parts.append(
                        f"【工作表：{sheet_name}】\n"
                        f"列名: {list(sheet_df.columns)}\n"
                        f"{sheet_df.to_csv(index=False)}"
                    )

                preview = "\n".join(preview_parts)
                all_sheet_content = "\n\n".join(content_parts)
                is_small = total_rows <= 100 and len(all_sheet_content) <= CONTENT_THRESHOLD
                return ParsedFile(
                    filename=filename,
                    file_type=file_type,
                    row_count=total_rows,
                    columns=[],
                    preview=preview,
                    is_small=is_small,
                    full_content=all_sheet_content if is_small else None,
                )
            elif file_type == "docx":
                document = Document(io.BytesIO(content))
                blocks = [p.text for p in document.paragraphs if p.text.strip()]
                blocks.extend(
                    "\t".join(cell.text for cell in row.cells)
                    for table in document.tables
                    for row in table.rows
                )
                text = "\n".join(blocks)
                return cls._parsed_text(filename, file_type, text)
            elif file_type == "pdf":
                with fitz.open(stream=content, filetype="pdf") as document:
                    text = "\n\n".join(page.get_text() for page in document)
                    pages = len(document)
                return cls._parsed_text(filename, file_type, text, unit="页", count=pages)
            else:
                raise ValueError(f"不支持的文件类型: {file_type}")

            row_count = len(df)
            columns = list(df.columns)

            preview_rows = min(5, row_count)
            preview_df = df.head(preview_rows)
            preview = f"文件: {filename}\n类型: {file_type}\n行数: {row_count}\n列数: {len(columns)}\n列名: {columns}\n\n前{preview_rows}行预览:\n{preview_df.to_string(index=False)}"

            full_content = None
            is_small = True

            if row_count <= 100:
                full_df = df.head(100)
                full_content = f"{preview}\n\n完整数据 (前100行):\n{full_df.to_string(index=False)}"
                is_small = True
            else:
                is_small = False
                full_content = None

            return ParsedFile(
                filename=filename,
                file_type=file_type,
                row_count=row_count,
                columns=columns,
                preview=preview,
                is_small=is_small,
                full_content=full_content,
            )

        except Exception as e:
            logger.error(f"文件解析失败 {filename}: {e}")
            raise ValueError(f"文件解析失败: {str(e)}")

    @staticmethod
    def _parsed_text(filename: str, file_type: str, text: str, unit: str = "段", count: Optional[int] = None) -> ParsedFile:
        text = text.strip()
        blocks = [block for block in text.splitlines() if block.strip()]
        row_count = count if count is not None else len(blocks)
        preview = f"文件: {filename}\n类型: {file_type}\n{unit}数: {row_count}\n\n{text[:5000]}"
        full_content = text if len(text) <= CONTENT_THRESHOLD else None
        return ParsedFile(filename, file_type, row_count, [], preview, full_content is not None, full_content)
