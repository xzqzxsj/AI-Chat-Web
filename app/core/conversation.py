"""把 LangGraph 保存的状态转换成前端需要的对话记录。

负责整理消息、隐藏内部上下文，并从 AI 消息中分离正文与推理内容。
Agent 使用工具时，一轮问答可能产生多条 AI 消息：例如先发出工具调用、说明正在处理，最后再给出答案。
如果把这些消息不加处理地显示出来，聊天记录会显得零碎。
该模块将一轮中的多条 AI 消息整理成一条最终回答，并把过程中找到的推理内容合并起来。
"""

import re
from typing import Any, Dict, List, Optional, Tuple

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from ..schemas.chat import MessageItem

# <think> 块：识别旧格式消息中 <think>...</think> 包裹的推理文本
THINK_RE = re.compile(r"<think>(.*?)</think>", re.DOTALL | re.IGNORECASE)
# 后端追加在用户消息末尾的运行环境说明 / 文件上下文，展示时去掉
_RUNTIME_FOOTER_RE = re.compile(r"\n+【运行环境】[^\n]*\s*$")
_FILE_CONTEXT_RE = re.compile(r"\n+【已上传文件(?:内容|信息)】.*$", re.DOTALL)


# LangChain 的 AIMessage 正文可能是字符串，也可能是包含多个内容块的列表。
# 这个函数统一把它转换为 “内容块列表”
def _iter_content_blocks(message: AIMessage) -> List[Dict[str, Any]]:
    """取出消息的内容块；只有纯文本的老消息伪造一个 text 块。"""
    blocks = getattr(message, "content_blocks", None)  # 如果消息已有 content_blocks，就使用它
    if isinstance(blocks, list) and blocks:
        return [b for b in blocks if isinstance(b, dict)]
    content = message.content
    if isinstance(content, str):  # 如果正文是字符串，则包装成一个文本块
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        return [b for b in content if isinstance(b, dict)]
    return []


def extract_reasoning_and_content(message: Any) -> Tuple[str, Optional[str]]:
    """从 AI 消息里拆出 正文（content）, 推理（reasoning）。

    正文与推理的区分优先用内容块判定：v3 协议下模型输出本身就是块状结构，
    `reasoning` 块与 `text` 块泾渭分明。没有 reasoning 块时退回
    `additional_kwargs` 的 reasoning_content；正文里残留的 <think>
    标签作为老数据兼容路径处理。
    """
    if not isinstance(message, AIMessage):
        content = str(getattr(message, "content", "") or "")
        return content, None

    text_parts: List[str] = []
    reasoning_parts: List[str] = []

    for block in _iter_content_blocks(message):
        block_type = block.get("type")
        if block_type == "text":
            text = block.get("text")
            if isinstance(text, str):
                text_parts.append(text)
        elif block_type == "reasoning":
            reasoning = block.get("reasoning")
            if isinstance(reasoning, str) and reasoning.strip():
                reasoning_parts.append(reasoning.strip())

    if not reasoning_parts:
        extra = message.additional_kwargs or {}
        rc = extra.get("reasoning_content") or extra.get("reasoning")
        if isinstance(rc, str) and rc.strip():
            reasoning_parts.append(rc.strip())

    raw_content = "".join(text_parts)

    # 兼容老消息：正文里可能还留着 <think> 标签
    for match in THINK_RE.finditer(raw_content):
        inline = match.group(1).strip()
        if inline:
            reasoning_parts.append(inline)
    if reasoning_parts:
        raw_content = THINK_RE.sub("", raw_content)

    reasoning = "\n\n".join(p for p in reasoning_parts if p).strip() or None
    return raw_content.strip(), reasoning  #  ("这是给用户看的回答", "这是推理内容")


def display_user_content(content: str) -> str:
    """清理用户消息中由后端添加的辅助上下文"""
    text = str(content or "")
    text = _RUNTIME_FOOTER_RE.sub("", text)
    text = _FILE_CONTEXT_RE.sub("", text)
    return text.strip()


def normalize_state_message(msg: Any) -> Optional[Tuple[str, str, Optional[str], Optional[Dict[str, str]]]]:
    """把 state 里的一条消息归一化成 (role, content, reasoning)。

    只保留 user / assistant 两种角色；工具消息、系统消息跳过。
    """
    if isinstance(msg, BaseMessage):
        if isinstance(msg, AIMessage):
            content, reasoning = extract_reasoning_and_content(msg)
            return "assistant", content, reasoning, None
        if isinstance(msg, HumanMessage):
            attachment = (msg.additional_kwargs or {}).get("attachment")
            return "user", display_user_content(str(msg.content or "")), None, attachment
        return None
    if isinstance(msg, dict):
        role = msg.get("role")
        if role == "assistant":
            return "assistant", str(msg.get("content") or ""), msg.get("reasoning"), None
        if role == "user":
            extra = msg.get("additional_kwargs") or {}
            return "user", display_user_content(str(msg.get("content") or "")), None, extra.get("attachment")
    return None


def get_messages_from_state(state: Dict[str, Any]) -> List[MessageItem]:
    """遍历 state["messages"]，将状态消息整理成 MessageItem 列表，用于构造前端需要的聊天记录。

    ReAct 循环里一轮对话会产生多条 AIMessage：
      - 只发起工具调用、正文为空的那条（拿不到答案）
      - 「先说话再调工具」的中间解说（正文不是最终答案）
      - 该轮最后一条真正有内容的回答
    这里每轮只保留最后一条有正文的 AI 消息；找不到正文时退化为最后一条有
    reasoning 的消息。中间各步的思考内容合并进该轮回答的 reasoning，避免丢失。
    """
    messages = state.get("messages", []) if isinstance(state, dict) else []
    result: List[MessageItem] = []
    turn_ai: List[Tuple[str, Optional[str]]] = []  # 连续的 AI 消息会被当作同一轮回答的一部分

    def flush_turn() -> None: # 整理连续的 AI 消息
        if not turn_ai:
            return
        chosen: Optional[int] = None # 最后一条有正文的 AI 消息编号
        for idx in range(len(turn_ai) - 1, -1, -1): # 选择最后一条有正文的消息作为最终回答
            if turn_ai[idx][0].strip(): # 取出 content 正文
                chosen = idx
                break
        if chosen is None:  # 如果整轮都没有正文，则选择最后一条有推理内容的消息。
            for idx in range(len(turn_ai) - 1, -1, -1):
                if turn_ai[idx][1]:  # 取出 reasoning 推理
                    chosen = idx
                    break
        if chosen is not None:
            # 把这一轮所有 AI 消息中的推理合并到最终回答中。
            reasoning = "\n\n".join(r for (_c, r) in turn_ai if r).strip() or None
            result.append(MessageItem(
                role="assistant",
                content=turn_ai[chosen][0],
                reasoning=reasoning,
            ))
        turn_ai.clear()  # 清理此前积累的 AI 消息

    for raw in messages:
        normalized = normalize_state_message(raw) # 每条原始消息交给 normalize_state_message() 统一格式
        if normalized is None:
            continue
        role, content, reasoning, attachment = normalized
        if role == "user": # 遇到用户消息时，先整理此前积累的 AI 消息，再添加用户消息
            flush_turn()
            result.append(MessageItem(role="user", content=content, reasoning=None, attachment=attachment))
        else:
            turn_ai.append((content, reasoning))  

    flush_turn()  # 整理最后一段积累的 AI 消息
    return result


def last_reply(messages: List[MessageItem]) -> Tuple[str, Optional[str]]:
    """返回最后一条 AI 回答的正文和推理（流式 done 事件用它校正终态）。"""
    for item in reversed(messages):
        if item.role == "assistant":
            return item.content, item.reasoning
    return "", None
