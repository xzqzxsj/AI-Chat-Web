import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv() # 加载 .env。后面调用 os.getenv(...) 时，便可以读取其中配置

# 读取数据库连接地址 DB_URI
DB_URI = os.getenv("DB_URI", "postgresql://postgres:root@127.0.0.1:5432/testdb")

# 读取要启动的沙箱 Docker 镜像名称
# 默认用自建的精简沙箱镜像：约 1GB，只带 execd + Python 依赖 + 中文字体 + ppt-master。
# 用 `docker build -f Dockerfile.sandbox.slim -t ppt-master-sandbox:slim .` 构建。
SANDBOX_IMAGE = os.getenv("SANDBOX_IMAGE", "ppt-master-sandbox:slim")

# 通过当前文件位置计算项目根目录
# __file__：当前文件 app/core/config.py
# .resolve()：取得规范化后的绝对路径
# .parents[2]：向上两级，得到项目根目录
PROJECT_ROOT = Path(__file__).resolve().parents[2]

# 得到项目的技能目录路径
LOCAL_SKILLS_DIR = PROJECT_ROOT / "skills"

# 上传文件在本机保存的位置；上传模块会用这个位置写入和读取文件
# 只有进程内的解析结果与之配套，重启即清空
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", str(PROJECT_ROOT / "data" / "uploads")))

# 主模型直接决定 PPT 能不能做出来：ppt-master 的工作流文档量很大，这里用
# DeepSeek 的强模型，PPT 和普通对话都走它，不再给 PPT 单独挂子智能体。
MODEL_NAME = os.getenv("MODEL_NAME", "deepseek:deepseek-v4-pro")

# Tavily-hosted MCP endpoint. Keep the key in an auth header instead of the URL.
TAVILY_API_KEY = os.getenv("TAVILY_API_KEY")
TAVILY_MCP_URL = os.getenv("TAVILY_MCP_URL", "https://mcp.tavily.com/mcp")

