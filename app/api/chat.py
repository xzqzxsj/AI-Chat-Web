"""聊天接口：流式对话（SSE），基于 LangGraph v3 流式协议。

接收用户消息，准备 Agent 所需上下文，调用 LangGraph Agent 流式执行，
再把模型和工具事件转换成浏览器可读的 SSE 事件。同时，它会更新会话列表中的标题、预览等元数据。
"""

import asyncio
import json
import logging
import warnings
from typing import Any, AsyncIterator, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from langchain_core.runnables import RunnableConfig

from ..agent.memory import ensure_user_habits
from ..core.context import MemoryContext
from ..core.conversation import get_messages_from_state, last_reply
from ..db import threads as thread_repo
from ..sandbox import ensure_user_dir, user_dir_name
from .deps import RuntimeState, get_runtime

logger = logging.getLogger(__name__)
router = APIRouter()


def _build_env_footer(workdir: str) -> str:
    """给发给 Agent 的消息末尾添加运行环境提示，包括用户的沙箱工作目录和技能目录 /skills/。
    这样 Agent 知道文件应从哪里读取、结果应保存到哪里.
    """
    return f"\n\n【运行环境】沙箱工作目录 {workdir}（你的文件都写在这里）；技能目录 /skills/。"


def _touch_thread(thread_id: str, user_id: str, message: str) -> None:
    """每次收到用户消息时刷新会话目录（chat_threads）；失败只告警，不影响聊天。

    message 必须是用户原始输入：文件上下文与环境脚注由 _prepare_message_context
    在之后拼接，不参与标题/预览，因此这里不做任何内部标记的清洗。
    """
    try:
        thread_repo.upsert_thread(
            thread_id=thread_id,
            user_id=user_id,
            title=thread_repo.derive_title(message),
            preview=thread_repo.derive_preview(message),
        )
    except Exception as e:
        # 如果元数据更新失败，代码只记录警告，不会因此中断聊天
        logger.warning(f"Failed to upsert thread metadata ({thread_id}): {e}")


def _finish_thread(thread_id: str, reply: str) -> None:
    """回答结束后用回答摘要更新会话列表的预览。"""
    if not (reply or "").strip():
        return
    try:
        thread_repo.update_preview(thread_id, thread_repo.derive_preview(reply))
    except Exception as e:
        logger.warning(f"Failed to update thread preview ({thread_id}): {e}")


def _prepare_message_context(
    rt: RuntimeState, message: str, file_id: Optional[str], user_id: str
) -> str:
    """拼出发给 agent 的完整消息：用户问题 + 文件上下文 + 运行环境说明。"""
    workdir = ensure_user_dir(user_id)
    file_context = ""

    if file_id and file_id in rt.uploaded_files:
        if rt.uploaded_file_owners.get(file_id) != user_id:
            raise ValueError("文件不存在")
        parsed = rt.uploaded_files[file_id]

        if parsed.is_small and parsed.full_content:
            file_context = f"\n\n【已上传文件内容】\n{parsed.full_content}\n\n请基于以上文件内容回答问题，同时给出回答时所依据的工作表名称。"
        else:
            # 上传接口已把文件放进该用户目录，这里只需告诉模型路径
            sandbox_path = f"{workdir}/{file_id}_{parsed.filename}"
            if parsed.file_type in {"xlsx", "xls"}:
                file_context = (
                    f"\n\n【已上传 Excel 工作簿】\n"
                    f"文件名: {parsed.filename}\n"
                    f"文件在沙箱中的路径: {sandbox_path}\n\n"
                    "处理要求：先枚举并报告工作簿里的全部工作表名称，再根据用户问题确定要检查哪些工作表。"
                    "涉及整个工作簿的汇总或比较时，必须检查所有相关工作表；不能默认只读第一个工作表。"
                    "回答时明确列出实际检查过的工作表名称；未检查的工作表不要声称已分析。\n"
                    "XLSX 示例（只读模式，读取全部工作表名称）：\n"
                    "```python\n"
                    "from openpyxl import load_workbook\n"
                    f"wb = load_workbook({sandbox_path!r}, read_only=True, data_only=True)\n"
                    "print(wb.sheetnames)\n"
                    "# 按问题选择 sheet；需要全表统计时遍历 wb.worksheets\n"
                    "for ws in wb.worksheets:\n"
                    "    print(ws.title, ws.max_row, ws.max_column)\n"
                    "```\n"
                    "XLS 文件使用 xlrd.open_workbook(path).sheet_names() 枚举工作表，再按需读取各表。\n"
                    f"【工作表及预览】\n{parsed.preview}"
                )
                return message + file_context + _build_env_footer(workdir)
            file_context = (
                f"\n\n【已上传文件信息】\n"
                f"文件名: {parsed.filename}\n"
                f"文件类型: {parsed.file_type}\n"
                f"文件在沙箱中的路径: {sandbox_path}\n"
                f"总行数: {parsed.row_count}\n"
                f"列名: {parsed.columns}\n\n"
                f"你可以使用 execute 工具在沙箱中运行命令来分析此文件。\n"
                f"沙箱环境为 Python 3.12，分析表格可使用 Python csv 模块；DOCX 可用 python-docx，PDF 可用 PyMuPDF(fitz)。\n"
                f"示例步骤：\n"
                f"1. 用 write_file 工具将分析代码写入 {workdir}/analyze.py\n"
                f"2. 用 execute 工具运行 `python3 {workdir}/analyze.py`\n"
                f"代码示例:\n"
                f"```python\n"
                f"import csv, json\n"
                f"with open('{sandbox_path}', 'r', encoding='utf-8') as f:\n"
                f"    reader = csv.DictReader(f)\n"
                f"    rows = list(reader)\n"
                f"# 根据用户问题编写统计逻辑\n"
                f"print(json.dumps({{'count': len(rows)}}, ensure_ascii=False))\n"
                f"```\n"
                f"请根据用户的具体问题编写对应的代码并执行，基于执行结果回答问题。\n\n"
                f"【文件预览】\n{parsed.preview}"
            )

    return message + file_context + _build_env_footer(workdir)


def _sse(event_type: str, payload: Dict[str, Any]) -> str:
    return f"data: {json.dumps({'type': event_type, **payload}, ensure_ascii=False)}\n\n"


def _coerce_text(value: Any) -> str:
    """Extract plain text from a message content (str or list of blocks)."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: List[str] = []
        for block in value:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return ""


# LangGraph v3 流式协议：推理 / 正文 / 工具调用是不同类型的内容块，由协议
# 直接给出通道，不需要再解析 <think> 标签。v3 目前是实验特性（beta），
# 升级 langgraph / langchain-core 时只需回归这一处。
AGENT_STREAM_VERSION = "v3"

# v3 是这里刻意采用的协议；LangGraph 每次启动都会为它发一条 beta 警告，容易被
# 误认为接口报错。只过滤这一条（按消息精确匹配），其它 beta 警告照常输出。
warnings.filterwarnings(
    "ignore",
    message="The v3 streaming protocol on Pregel is experimental.",
    category=DeprecationWarning,
)

# 只有根命名空间（顶层图）的模型输出算本轮回答；子 agent / 子图的 token
# 由各自的 namespace 携带，不应混进主气泡。
_ROOT_NAMESPACE: tuple = ()

_TOOL_OUTPUT_LIMIT = 300


def _as_text(value: Any) -> str:
    """把任意工具输出转成可展示文本（工具可能返回 int / dict / ToolMessage）。"""
    if value is None:
        return ""
    content = getattr(value, "content", None)  # ToolMessage 之类的消息对象
    if content is not None:
        value = content
    text = _coerce_text(value)
    if text:
        return text
    return str(value)


def _protocol_payload(data: Any) -> Any:
    """v3 的 params.data 对 messages/tools 是 (payload, metadata) 二元组。"""
    if isinstance(data, tuple) and data:
        return data[0]
    return data


def _tool_events(payload: Any, seen_calls: set) -> List[str]: 
    """把 method="tools" 的协议事件翻译成 tool_call / tool_result，把工具生命周期事件转换成前端事件："""
    if not isinstance(payload, dict):
        return []

    kind = payload.get("event")
    call_id = payload.get("tool_call_id")

    if kind == "tool-started":
        if call_id in seen_calls:
            return []
        seen_calls.add(call_id)
        return [_sse("tool_call", {"name": payload.get("tool_name") or "tool"})]

    if kind == "tool-finished":
        output = _as_text(payload.get("output")).strip()
        if len(output) > _TOOL_OUTPUT_LIMIT:
            output = output[:_TOOL_OUTPUT_LIMIT] + "..."
        return [_sse("tool_result", {"output": output})]

    if kind == "tool-error":
        message = _as_text(payload.get("message")).strip() or "工具执行失败"
        return [_sse("tool_result", {"output": message[:_TOOL_OUTPUT_LIMIT], "error": True})]

    return []


async def _stream_sse(
    rt: RuntimeState,
    message: str,
    thread_id: str,
    user_id: str,
    file_id: Optional[str] = None,
) -> AsyncIterator[str]:
    """消费 LangGraph v3 流式协议，逐个产出 SSE 事件。

    只翻译三类事件，其余（values / lifecycle）忽略：
      - messages：一次模型调用的内容块，delta.type 直接给出通道
          text-delta      → delta(channel=answer)
          reasoning-delta → delta(channel=reasoning)
          tool_call_chunk → tool_call
      - tools：工具执行生命周期，tool-started / tool-finished / tool-error
      - message-start / message-finish：界定一次模型调用

    只有根命名空间（顶层图）的输出算本轮回答：以后若再引入子图，它们的 token
    也不会混进主气泡。

    「过程解说 vs 最终答案」：一条消息若发起了工具调用，它的正文只是中间解说，
    在 message-finish 时降级为 progress 并让前端 reset；最终答案由最后
    一条不带工具调用的消息给出。收尾时再用图的最终 state 校正 reply/reasoning，
    保证与 /api/history 看到的完全一致。
    """
    reasoning_parts: List[str] = []
    answer_parts: List[str] = []       # 当前这条模型消息的正文
    last_answer_text = ""              # 最近一段像样的正文，作为兜底
    message_has_tool_call = False
    seen_tool_calls: set = set()  # 已经通知过前端的工具调用 ID，避免同一次调用重复显示。
    # Agent 的工具调用信息可能通过不同的流事件到达：
    # 工具事件 tool-started 或 模型消息里的 tool_call_chunk 或 tool_call

    try:
        # 调用 Agent 前的准备
        await ensure_user_habits(rt.store, user_id)
        await asyncio.to_thread(_touch_thread, thread_id, user_id, message)
        full_message = await asyncio.to_thread(
            _prepare_message_context, rt, message, file_id, user_id
        )

        logger.info(f"Streaming chat: thread_id={thread_id}, file_id={file_id}")
        config = RunnableConfig(configurable={"thread_id": thread_id})
        context = MemoryContext(user_id=user_id)

        # 启动 Agent 流
        attachment = None
        parsed_file = rt.uploaded_files.get(file_id) if file_id else None
        if parsed_file:
            attachment = {"file_id": file_id, "filename": parsed_file.filename, "file_type": parsed_file.file_type}
        stream = await rt.agent.astream_events(
            {"messages": [{"role": "user", "content": full_message, "additional_kwargs": {"attachment": attachment} if attachment else {}}]},
            config,
            version=AGENT_STREAM_VERSION,
            context=context,
        )

        async for event in stream:
            method = event.get("method")
            params = event.get("params") or {}
            data = _protocol_payload(params.get("data"))
            namespace = tuple(params.get("namespace") or ())

            # 工具事件：转交给 _tool_events()，变成 tool_call、tool_result。
            if method == "tools":
                for ev in _tool_events(data, seen_tool_calls):
                    yield ev
                continue

            if method != "messages" or not isinstance(data, dict): # 不是 messages 跳过
                continue

            if namespace != _ROOT_NAMESPACE:
                # 子图的 token 不进主气泡（当前没有子智能体，留作兜底）
                continue

            kind = data.get("event")

            if kind == "message-start":
                answer_parts.clear()
                message_has_tool_call = False
                continue

            if kind == "content-block-delta":
                delta = data.get("delta") or {}
                delta_type = delta.get("type")

                if delta_type == "text-delta":
                    text = delta.get("text") or ""
                    if text:
                        answer_parts.append(text)
                        yield _sse("delta", {"channel": "answer", "content": text})

                elif delta_type == "reasoning-delta":
                    reasoning = delta.get("reasoning") or ""
                    if reasoning:
                        reasoning_parts.append(reasoning)
                        yield _sse(
                            "delta", {"channel": "reasoning", "content": reasoning}
                        )

                elif delta_type == "block-delta":
                    fields = delta.get("fields") or {}
                    if fields.get("type") == "tool_call_chunk":
                        message_has_tool_call = True
                        call_id = fields.get("id")
                        name = fields.get("name")
                        if name and (call_id is None or call_id not in seen_tool_calls):
                            if call_id is not None:
                                seen_tool_calls.add(call_id)
                            yield _sse("tool_call", {"name": name})
                continue

            if kind == "content-block-finish":
                content = data.get("content") or {}
                if content.get("type") == "tool_call":
                    message_has_tool_call = True
                    call_id = content.get("id")
                    if call_id is None or call_id not in seen_tool_calls:
                        if call_id is not None:
                            seen_tool_calls.add(call_id)
                        yield _sse("tool_call", {"name": content.get("name") or "tool"})
                continue

            if kind == "message-finish":
                text = "".join(answer_parts).strip()
                answer_parts.clear()
                if message_has_tool_call:  # 这条AI消息是在调用工具，正文只是过程解说
                    if text:
                        last_answer_text = text
                        yield _sse("progress", {"content": text}) # 把一段“处理中”的说明作为 SSE 事件发送给前端
                        yield _sse("reset", {})  # 发送 reset，清除回答区域中的这段临时文字，避免被当成最终答案
                elif text:
                    last_answer_text = text
                continue

        final_state = await stream.output()
    except Exception as e:
        logger.error(f"Streaming chat error: thread_id={thread_id}: {e}", exc_info=True)
        yield _sse("error", {"message": str(e).strip() or type(e).__name__})
        return

    # 用图的最终 state 校正终态：与历史接口共用同一套折叠逻辑
    reply, reasoning = "", None
    try:
        reply, reasoning = last_reply(get_messages_from_state(final_state or {}))
    except Exception as e:
        logger.warning(f"Failed to read final state ({thread_id}): {e}")

    if not (reply or "").strip():  # 取不到正文，则回退到流式过程中保存的 last_answer_text
        reply = last_answer_text
    if not reasoning:   # 若取不到推理，则合并流式收集到的推理片段
        reasoning = "\n\n".join(p for p in reasoning_parts if p.strip()).strip() or None

    await asyncio.to_thread(_finish_thread, thread_id, reply)
    logger.info(
        f"Streaming chat completed: thread_id={thread_id}, reply_length={len(reply)}"
    )
    yield _sse("done", {"reply": reply, "reasoning": reasoning})


def _stream_headers() -> Dict[str, str]:
    return {
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
    }


@router.post("/chat/stream")
async def chat_stream(request: Request, rt: RuntimeState = Depends(get_runtime)):
    """调用 Agent 流式生成回答，通过 SSE 把回答、推理和工具状态逐步发回前端。
    
    可选携带 file_id：带了文件就注入文件上下文，不带则按纯聊天处理。
    """
    if not rt.agent:
        raise HTTPException(status_code=500, detail="Agent not initialized")
    body = await request.body()
    data = json.loads(body) if body else {}
    message = data.get("message", "")
    thread_id = data.get("thread_id", "default-thread")
    user_id = data.get("user_id", "local-user")
    file_id = data.get("file_id") or None
    if not message.strip():
        raise HTTPException(status_code=400, detail="消息内容不能为空")

    # user_id 是否符合沙箱目录名规则
    try:
        user_dir_name(user_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # 如果会话已存在，是否属于当前用户
    try:
        owner = await asyncio.to_thread(thread_repo.get_thread_owner, thread_id)
    except Exception as e:
        # 元数据表查不到不影响聊天
        logger.warning(f"Ownership check failed ({thread_id}): {e}")
        owner = None
    if owner is not None and owner != user_id:
        # 归属校验放在创建流响应之前，因为 SSE 一旦开始发送，HTTP 状态码就不能再正常改成 404
        # 用 404 而不是 403，避免泄露「该会话存在」
        raise HTTPException(status_code=404, detail="会话不存在")

    if file_id and (file_id not in rt.uploaded_files or rt.uploaded_file_owners.get(file_id) != user_id):
        raise HTTPException(status_code=404, detail="文件不存在或已不可用")

    return StreamingResponse(
        _stream_sse(rt, message, thread_id, user_id, file_id),
        media_type="text/event-stream",
        headers=_stream_headers(),
    )
