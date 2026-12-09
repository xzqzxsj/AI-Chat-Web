"""创建 DeepAgent：模型、中间件、记忆与技能文件后端。"""

import logging
from typing import Any

from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, FilesystemBackend, StoreBackend
from deepagents.profiles import (
    GeneralPurposeSubagentProfile,
    HarnessProfile,
    register_harness_profile,
)
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.postgres.aio import AsyncPostgresStore
from fastmcp.client import Client
from langchain.mcp import MCPAdapter
from ..core.config import LOCAL_SKILLS_DIR, MODEL_NAME, TAVILY_API_KEY, TAVILY_MCP_URL
from ..core.context import MemoryContext
from ..sandbox import get_sandbox_backend
from .memory import AGENTS_NAMESPACE, _GlobalAgentsStore
from .namespace import user_namespace
from .ppt import PPT_INSTRUCTIONS

logger = logging.getLogger(__name__)


def disable_general_purpose_subagent() -> None:
    """关掉 deepagents 默认加的 general-purpose 子智能体（连带 task 工具）。

    不关的话 `subagents` 留空也照样会多出一个 task 工具，模型仍可能把活儿
    委托出去、过程再次消失在子图里。deepagents 的官方开关是 harness profile。
    """
    register_harness_profile(
        MODEL_NAME,
        HarnessProfile(
            general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False)
        ),
    )


async def create_agent(checkpointer: AsyncPostgresSaver, store: AsyncPostgresStore) -> Any:
    backend = get_sandbox_backend() # OpenSandbox 容器后端，供 Agent 执行任务和访问工作文件
    if backend is None:
        # 沙箱在 lifespan 里随服务启动创建，这里拿到 None 说明启动顺序被改坏了
        raise RuntimeError("沙箱未启动，无法创建 Agent")

    composite = CompositeBackend(
        default=backend,
        routes={
            # AGENTS.md 是全局配置：单独路由到全局命名空间（仅存一份），
            # habits.md 仍按用户命名空间隔离。
            "/memories/AGENTS.md": StoreBackend(
                namespace=lambda _rt: AGENTS_NAMESPACE,
                store=_GlobalAgentsStore(store),
            ),
            "/memories/": StoreBackend(
                namespace=user_namespace,
                store=store,
            ),
            "/skills/": FilesystemBackend( 
                root_dir=str(LOCAL_SKILLS_DIR),  # /skills/ 路由到本地的 skills 目录
                virtual_mode=True,
            ),
        },
    )

    # 不挂子智能体：主模型自己就能跑完 ppt-master
    disable_general_purpose_subagent()

    tools = []
    if TAVILY_API_KEY:
         async with MCPAdapter(Client(TAVILY_MCP_URL, auth=TAVILY_API_KEY)) as adapter:
            try:
                tools = await adapter.list_tools()
            except Exception:
                logger.exception("Unable to connect to the configured Tavily MCP server")
                raise
            if not tools:
                raise RuntimeError("Tavily MCP connected but exposed no tools")
            logger.info("Loaded %d tool(s) from Tavily MCP", len(tools))

            agent = create_deep_agent(
                model=MODEL_NAME,
                system_prompt=PPT_INSTRUCTIONS,
                context_schema=MemoryContext,
                memory=["/memories/AGENTS.md", "/memories/habits.md"],
                skills=["/skills/"],
                checkpointer=checkpointer,
                backend=composite,
                tools=tools,
            )
            return agent
    else:
        logger.info("TAVILY_API_KEY is not configured; web search is disabled")
        return create_deep_agent(
            model=MODEL_NAME,
            system_prompt=PPT_INSTRUCTIONS,
            context_schema=MemoryContext,
            memory=["/memories/AGENTS.md", "/memories/habits.md"],
            skills=["/skills/"],
            checkpointer=checkpointer,
            backend=composite
        )








    #     mcp_client = MultiServerMCPClient(
    #         {
    #             "tavily": {
    #                 "transport": "streamable_http",
    #                 "url": TAVILY_MCP_URL,
    #                 "headers": {"Authorization": f"Bearer {TAVILY_API_KEY}"},
    #             }
    #         }
    #     )
    #     try:
    #         tools = await mcp_client.get_tools()
    #     except Exception:
    #         logger.exception("Unable to connect to the configured Tavily MCP server")
    #         raise
    #     if not tools:
    #         raise RuntimeError("Tavily MCP connected but exposed no tools")
    #     logger.info("Loaded %d tool(s) from Tavily MCP", len(tools))
    # else:
    #     logger.info("TAVILY_API_KEY is not configured; web search is disabled")

    # agent = create_deep_agent(
    #     model=MODEL_NAME,
    #     system_prompt=PPT_INSTRUCTIONS,
    #     context_schema=MemoryContext,
    #     memory=["/memories/AGENTS.md", "/memories/habits.md"],
    #     skills=["/skills/"],
    #     checkpointer=checkpointer,
    #     backend=composite,
    #     tools=tools,
    # )
    # return agent
