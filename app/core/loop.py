"""uvicorn 的事件循环工厂。

psycopg 的异步连接不能跑在 Windows 默认的 ProactorEventLoop 上（uvicorn 在
Windows 上默认就用它），而 AsyncPostgresSaver / AsyncPostgresStore 必须用异步
连接。这里在 Windows 下显式换成 SelectorEventLoop，其它平台仍走 uvicorn 的
默认选择。
"""

import asyncio


def selector_loop_factory() -> asyncio.AbstractEventLoop:
    return asyncio.SelectorEventLoop()
