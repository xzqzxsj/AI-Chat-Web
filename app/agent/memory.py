"""Agent 记忆：全局 AGENTS.md 与按用户的 habits.md。

这两类内容都存放在 LangGraph 的 PostgreSQL Store 中，不是普通磁盘文件。
"""

import logging
from typing import Any

from langgraph.store.postgres.aio import AsyncPostgresStore

logger = logging.getLogger(__name__)


AGENTS_MEMORY = """你是一个智能助手，可以通过持续对话学习和记录用户的习惯与偏好。

## 关于用户习惯记录

在对话过程中，你应当主动观察用户的行为、言论和选择，识别以下类型的信息：

### 应该记录的内容：
- **编程语言与技术偏好**：用户常用的编程语言、框架、工具、代码风格等
- **工作习惯**：用户的工作流程、时间安排、常用工具、偏好的方法论等
- **沟通与输出偏好**：用户偏好的语言（中文/英文）、输出详细程度、格式要求、回复风格等
- **其他特征**：用户的特殊需求、注意事项、习惯、个人特点等

### 记录规则：
1. 使用 `edit_file` 工具将识别到的用户习惯、偏好和个人特点追加到 `/memories/habits.md` 的对应分类下
2. 记录格式为：`- [具体习惯描述] (来源：YYYY-MM-DD 对话)`
3. 每次只记录新发现的用户习惯，不要重复已有内容
4. 如果用户明确要求"记住"某事，务必记录
5. 每个用户的习惯记录是相互隔离的，你只需关注当前对话用户

### 不应记录的内容：
- 临时性信息（如"我今天迟到了"、"帮我订个会议室"）
- 一次性任务请求
- 简单问答的答案
- 敏感信息（密码、密钥、身份证号等）
- 过期或无意义的闲聊

## PPT 制作

**重要约束：绝不主动向用户提起、推销或询问是否需要制作 PPT。** 用户可能只是在闲聊、提问或做文件分析，不要主动提及 PPT，也不要主动给出 PPT 相关建议。

只有当用户明确表达"做PPT/制作演示文稿/生成PPT/create PPT/做幻灯片/导出pptx"等意图时，才按系统提示里的「PPT 制作流程」自己动手做完：你有 `execute` 和文件工具，直接在沙箱里跑 ppt-master，不要把这件事委托出去，也不要另写 python-pptx 脚本代替它。

拿到产物后，把 `/api/sandbox/download?path=...` 链接原样返回给用户，不要替用户追问他没提到的细节。
"""

# LangGraph Store 用两项定位一条记录：
# - namespace：类似分组或作用域。
# - key：分组中的记录名称。
AGENTS_NAMESPACE = ("global",)
AGENTS_KEY = "/AGENTS.md"

# `("global",)` 和 "/AGENTS.md" 一起指向唯一一份全局记忆。
# 用户习惯则使用 (user_id,) 作为 namespace、`"/habits.md"` 作为 key

class _GlobalAgentsStore:
    """把 composite 剥离出的 "/" 归一化回 "/AGENTS.md" 的 Store 包装。

    CompositeBackend 对路由前缀与文件路径完全相等的路径（"/memories/AGENTS.md"）
    会把传入后端的 key 剥成 "/"，这里统一还原，保证全局只存一份 key="/AGENTS.md"。
    """

    def __init__(self, store: Any):
        self._store = store

    @staticmethod
    def _key(key: str) -> str:
        return AGENTS_KEY if key == "/" else key

    def get(self, namespace, key, *args, **kwargs):
        return self._store.get(namespace, self._key(key), *args, **kwargs)

    def aget(self, namespace, key, *args, **kwargs):
        return self._store.aget(namespace, self._key(key), *args, **kwargs)

    def put(self, namespace, key, value, *args, **kwargs):
        return self._store.put(namespace, self._key(key), value, *args, **kwargs)

    def aput(self, namespace, key, value, *args, **kwargs):
        return self._store.aput(namespace, self._key(key), value, *args, **kwargs)

    def delete(self, namespace, key, *args, **kwargs):
        return self._store.delete(namespace, self._key(key), *args, **kwargs)

    def adelete(self, namespace, key, *args, **kwargs):
        return self._store.adelete(namespace, self._key(key), *args, **kwargs)

    def __getattr__(self, name):  # 把其他属性和方法转交给原 store
        return getattr(self._store, name)

# 应用启动
async def ensure_agents_memory(store: AsyncPostgresStore):
    """确保数据库中的全局 AGENTS.md 存在且为最新版本，应用更新了 AGENTS_MEMORY 后及时更新。"""
    current = {"content": AGENTS_MEMORY, "encoding": "utf-8"}  # 当前版本
    existing = await store.aget(AGENTS_NAMESPACE, AGENTS_KEY)
    if existing:
        value = getattr(existing, "value", None) or {}
        stored_content = value.get("content") if isinstance(value, dict) else None

        # 记录内容和代码中的 AGENTS_MEMORY 一样，直接返回
        if stored_content == AGENTS_MEMORY:
            return

        # 如果已存在但内容不一样，就用当前代码中的版本更新它
        logger.info("Global /AGENTS.md differs from current version, updating.")
        await store.aput(AGENTS_NAMESPACE, AGENTS_KEY, current)
        return

    # 如果记录不存在，就创建记录
    await store.aput(AGENTS_NAMESPACE, AGENTS_KEY, current)
    logger.info("Created global /AGENTS.md")

# 用户开始使用记忆
async def ensure_user_habits(store: AsyncPostgresStore, user_id: str):
    """确保指定用户有一份初始的习惯记录"""
    HABITS_KEY = "/habits.md"
    NAMESPACE = (user_id,)

    existing = await store.aget(NAMESPACE, HABITS_KEY)
    if existing:  # 已存在 /habits.md：直接返回，不覆盖用户已有记忆
        return

    initial_content = """# 用户习惯记录

_此文件由 Agent 自动维护，持续记录用户的偏好、习惯和特点。_

## 编程语言与技术偏好
<!-- 用户使用的编程语言、框架、工具等偏好 -->

## 工作习惯
<!-- 用户的工作时间、工作流程、常用工具等 -->

## 沟通与输出偏好
<!-- 用户的语言风格、输出格式、详细程度等偏好 -->

## 其他特征
<!-- 用户的特殊习惯、需求、注意事项等 -->

---

_记录格式：_  
_## [类别名称]_  
_- [具体习惯描述] (来源：YYYY-MM-DD 对话)_
"""
    # 不存在：写入一个带分类标题的初始模板，例如技术偏好、工作习惯和沟通偏好
    await store.aput(NAMESPACE, HABITS_KEY, {
        "content": initial_content,
        "encoding": "utf-8",
    })
    logger.info(f"Created /habits.md for user: {user_id}")
