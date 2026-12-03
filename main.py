import sys
import uvicorn
from app import app

if __name__ == "__main__":
    # AsyncPostgresSaver 依赖 psycopg 的异步连接，它在 Windows 上不能跑在 uvicorn 默认的 ProactorEventLoop 里，
    # 改成 SelectorEventLoop。
    loop = "app.core.loop:selector_loop_factory" if sys.platform == "win32" else "auto"
    # 启动 Uvicorn；监听本机回环地址，默认不能直接从其他电脑访问
    uvicorn.run(app, host="127.0.0.1", port=8088, loop=loop)
