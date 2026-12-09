"""FastAPI 应用入口：数据库/沙箱/Agent 初始化 + 路由挂载。"""

from contextlib import AsyncExitStack, asynccontextmanager
import asyncio
import logging
import sys
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.store.postgres.aio import AsyncPostgresStore
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool  


from .agent.memory import ensure_agents_memory
from .agent.setup import create_agent
from .api import router
from .api.deps import RuntimeState
from .core.config import DB_URI, SANDBOX_IMAGE
from .core.uploads import reset_uploads
from .db import dispose_engine
from .db.threads import ensure_schema
from .sandbox import start_sandbox, stop_sandbox

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger(__name__)

load_dotenv()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """FastAPI 的应用生命周期管理器。应用启动/关闭时的初始化和清理。"""
    # psycopg 的异步连接只能跑在 SelectorEventLoop 上；
    # uvicorn 在 Windows 上默认的 ProactorEventLoop 会让连接直接抛 InterfaceError
    # 这里提前给出可操作的提示，而不是等第一次请求才失败。
    if sys.platform == "win32" and isinstance(
        asyncio.get_running_loop(), asyncio.ProactorEventLoop
    ):
        raise RuntimeError(
            "Windows 上需要用 SelectorEventLoop 启动：请用 `python main.py`，"
            "或给 uvicorn 加 `--loop app.core.loop:selector_loop_factory`。"
        )

    logger.info("Initializing database connections...")

    # AsyncExitStack 统一托管清理：启动失败、被取消、正常退出都走同一条路径。
    async with AsyncExitStack() as stack:
        # checkpoint 与 store 共用一个连接池
        # 创建异步数据库连接池
        pool = AsyncConnectionPool(
            conninfo=DB_URI,
            min_size=1,  # 至少保留 1 条连接
            max_size=10, # 最多 10 条连接
            open=False,
            kwargs={
                "autocommit": True,  # 连接池默认开启自动提交，避免忘记 commit 导致事务未提交
                "prepare_threshold": 0,  # 关闭预编译，避免 psycopg 2.0 的 prepare 阈值导致的性能问题
                "row_factory": dict_row,  # 使用 dict_row 返回行数据
            },
        )
        # 打开连接池
        await pool.open()
        await pool.wait()
        stack.push_async_callback(pool.close)

        # 同一个连接池供两种组件使用：
        # checkpointer 保存按会话区分的 Agent 图状态和对话历史
        # store 保存跨对话的记忆，例如全局 AGENTS.md 和用户的 habits.md
        checkpointer = AsyncPostgresSaver(pool)
        store = AsyncPostgresStore(pool)

        # setup() 会初始化它们所需的数据库结构
        await checkpointer.setup()
        await store.setup()

        # 使用配置的 Docker 镜像启动 OpenSandbox 容器
        start_sandbox(SANDBOX_IMAGE)
        # 回调 LIFO：先释放 SQLAlchemy 引擎的连接池，再停沙箱，最后关闭 LangGraph 使用的异步连接池
        stack.callback(stop_sandbox)
        stack.callback(dispose_engine)

        # 创建 Agent 并放到应用状态中
        agent = await create_agent(checkpointer, store)
        # 创建 Agent，并将 Agent、Store、Checkpointer 放进 RuntimeState，挂到 app.state.runtime。
        # API 路由通过 get_runtime() 取得这些运行时对象。
        app.state.runtime = RuntimeState(
            store=store, checkpointer=checkpointer, agent=agent
        )

        ensure_schema()  # 确保项目自己的 chat_threads 表存在
        await ensure_agents_memory(store)  # 确保全局记忆 AGENTS.md 在 Store 中存在且是当前版本
        reset_uploads()  # 清理上次进程遗留的 .bin 上传缓存。

        logger.info("Application started successfully.")
        try:
            yield   # 从这里开始，FastAPI 开始处理请求
        finally:
            # 应用关闭时，执行 finally，将 app.state.runtime 设为 None
            app.state.runtime = None
        # 随后 AsyncExitStack 关闭数据库连接池和沙箱等资源
    logger.info("Application shut down.")

# 创建应用
app = FastAPI(title="AI Chat Web", lifespan=lifespan)

# 添加跨域中间件。当前配置允许所有来源、方法和请求头。
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 把 app/api/ 中汇总的路由统一注册到 /api 前缀下。
app.include_router(router, prefix="/api")


@app.get("/")
async def root():
    frontend_path = Path(__file__).parent.parent / "static" / "index.html"
    if frontend_path.exists():
        return FileResponse(str(frontend_path))
    return {"status": "ok", "message": "AI Chat API is running"}


@app.get("/@vite/client")
async def vite_client():
    return Response(content="", media_type="text/javascript")

