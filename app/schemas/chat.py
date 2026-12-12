from datetime import datetime
from typing import Optional, List

from pydantic import BaseModel


class ChatRequest(BaseModel):
    message: str
    thread_id: str = "default-thread"
    user_id: str = "local-user"
    file_id: Optional[str] = None


class FileAttachment(BaseModel):
    file_id: str
    filename: str
    file_type: str


class MessageItem(BaseModel):
    role: str
    content: str
    timestamp: Optional[str] = None
    reasoning: Optional[str] = None
    attachment: Optional[FileAttachment] = None


class ChatHistoryResponse(BaseModel):
    thread_id: str
    messages: List[MessageItem]


class ThreadInfo(BaseModel):
    thread_id: str
    title: Optional[str] = None
    preview: Optional[str] = None
    message_count: int = 0
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class ThreadListResponse(BaseModel):
    items: List[ThreadInfo] = []
    next_cursor: Optional[str] = None


class ThreadRenameRequest(BaseModel):
    title: str


class FileAnalysisResponse(BaseModel):
    file_id: str
    filename: str
    file_type: str
    row_count: int
    columns: List[str]
    preview: str
    analysis_type: str


class ChatWithFileRequest(BaseModel):
    message: str
    thread_id: str = "default-thread"
    user_id: str = "local-user"
    file_id: Optional[str] = None
