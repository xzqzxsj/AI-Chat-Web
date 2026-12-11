"""运行期依赖：由 lifespan 创建，挂在 app.state 上，按请求注入。

agent / checkpointer / store 在应用启动时构建，之后只读；上传文件的解析结果
缓存在这里（原始字节在 core.uploads 里落盘），供文件上传与聊天两个接口共用。
每个 FastAPI 实例各有一份，不再是模块级单例。
"""

from typing import Any, Dict
from fastapi import Request
from ..core.files import ParsedFile


class RuntimeState:  
    """应用级运行时依赖与上传文件元数据。"""

    def __init__(self, store: Any, checkpointer: Any, agent: Any) -> None:
        self.store = store
        self.checkpointer = checkpointer
        self.agent = agent  # 已经创建好的 DeepAgent，API 收到聊天请求时调用它
        # file_id 到 ParsedFile 的字典，暂存当前进程中的上传文件解析结果，供上传接口和聊天接口共享。
        self.uploaded_files: Dict[str, ParsedFile] = {}
        # 上传文件的所有者；文件 ID 是随机标识，但不能代替归属校验。
        self.uploaded_file_owners: Dict[str, str] = {}

# 传入当前 HTTP 请求对应的 Request 对象
def get_runtime(request: Request) -> RuntimeState:
    """FastAPI 依赖：取当前应用的 RuntimeState。"""
    return request.app.state.runtime    # request.app 是处理请求的 FastAPI 应用实例
