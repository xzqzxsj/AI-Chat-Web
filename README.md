# AI Chat Web（PPT 创作助手）

这是一个基于 FastAPI、DeepAgents 与 LangGraph 的本地 Web 应用。用户通过浏览器与 AI 对话，上传 CSV、Excel、TXT、Word（DOCX）和 PDF 文件供 Agent 分析；已上传文件也会列在侧边栏中，可直接打开原始文件。Agent 可读取 `skills/ppt-master` 中的 PPT 工作流，并在 OpenSandbox 容器中执行相关脚本、生成演示文稿。对话线程与 Agent 状态保存在 PostgreSQL。

## 项目组成

- `app/api/`：聊天、线程、文件、沙箱相关 HTTP 接口。
- `app/agent/`：Agent、模型、记忆与 PPT 指令配置。
- `app/core/`：配置、对话上下文、上传及文件处理。
- `app/db/`：SQLAlchemy 数据库模型和线程数据访问。
- `app/sandbox/`：创建和管理 OpenSandbox 沙箱。
- `app/schemas/`：请求/响应数据结构。
- `static/index.html`：内置 Web 页面。
- `skills/ppt-master/`：PPT 技能文档、工作流、脚本和模板素材。

## 运行依赖

除 Python 依赖外，运行还需要：

1. **PostgreSQL**：数据库已启动，应用连接用户具有建表权限。
2. **OpenSandbox 服务**：应用通过 `opensandbox` SDK 创建容器；服务地址和 API Key 需按该 SDK/服务端配置好。
3. **Docker 可用的镜像构建环境**：用于构建沙箱镜像；若 OpenSandbox 由远端服务管理，镜像还需能被该服务拉取。
4. **DeepSeek API 凭据**：默认模型是 `deepseek:deepseek-v4-pro`，需要有效的 `DEEPSEEK_API_KEY` 并允许访问模型 API。

## 配置

在项目根目录创建或编辑 `.env`。不要把真实密钥提交到版本库：

```dotenv
DB_URI=postgresql://用户名:密码@127.0.0.1:5432/数据库名
DEEPSEEK_API_KEY=你的DeepSeek密钥
MODEL_NAME=deepseek:deepseek-v4-pro
SANDBOX_IMAGE=ppt-master-sandbox:slim
OPEN_SANDBOX_API_KEY=你的OpenSandbox服务密钥
OPEN_SANDBOX_DOMAIN=localhost:8080
TAVILY_API_KEY=你的Tavily密钥
# 可选；默认使用 Tavily 官方远程 MCP 地址
TAVILY_MCP_URL=https://mcp.tavily.com/mcp
```

数据库默认值为 `postgresql://postgres:root@127.0.0.1:5432/testdb`。OpenSandbox 地址和凭据变量应与所部署服务及 SDK 版本匹配。不要复制或公开仓库中可能存在的本地 `.env` 密钥；若密钥曾暴露，请先在对应服务轮换。

## 启动步骤

### 1. 安装 Python 依赖

需要 Python 3.11 或更高版本。推荐使用 `uv`：

```powershell
uv sync
```

也可激活虚拟环境后以 pip 安装项目依赖。

### 2. 准备数据库与 OpenSandbox

启动 PostgreSQL，并确认 `.env` 的 `DB_URI` 可连通。启动并配置 OpenSandbox 服务，确认 `OPEN_SANDBOX_DOMAIN`、`OPEN_SANDBOX_API_KEY` 与其部署一致。

### 3. 构建沙箱镜像

在项目根目录执行：

```powershell
docker build -f Dockerfile.sandbox.slim -t ppt-master-sandbox:slim .
```

该命令生成本地 Docker 镜像 `ppt-master-sandbox:slim`。`Dockerfile.sandbox.slim` 是精简沙箱配方；`Dockerfile.sandbox` 使用 OpenSandbox code-interpreter 基础镜像，构建完整版本。镜像需要由 OpenSandbox 服务所在环境访问。

### 4. 启动应用

在项目根目录运行（要先启动 opensandbox-server）：

```powershell
uv run python main.py
```

Windows 下使用此入口可启用项目配置的 SelectorEventLoop，适配 psycopg 异步连接。应用默认监听 `http://127.0.0.1:8088`，在浏览器打开即可使用。

## 启动行为与故障排查

应用启动时会连接 PostgreSQL、初始化 LangGraph 与线程相关表、创建沙箱并初始化 Agent。数据库或沙箱创建失败会导致启动失败。PPT 技能同步及部分依赖 bootstrap 由沙箱管理逻辑处理；首次启动可能需要较长时间。

- **数据库连接失败**：检查 PostgreSQL 是否运行、数据库是否存在、`DB_URI` 和账号权限。
- **沙箱创建失败**：检查 OpenSandbox 服务状态、服务地址与 API Key，以及镜像是否对服务端可见。
- **模型调用失败**：检查 `DEEPSEEK_API_KEY`、模型名称和网络访问。
- **网络搜索**：配置 `TAVILY_API_KEY` 后重启应用，Agent 启动时会连接 Tavily MCP 并加载其工具；未配置时搜索功能关闭。可通过 `TAVILY_MCP_URL` 指定 MCP 服务地址。
- **PPT 脚本或字体异常**：确认使用了项目 Dockerfile 构建的镜像，并查看应用日志中的技能同步/bootstrap 信息。

## 重要说明

- `data/uploads/` 保存运行期上传文件；应用启动会重置上一进程遗留的上传数据。
- `.env` 包含凭据，应保留在本地且不要提交。
- `skills/ppt-master/` 是技能运行的重要资源目录，构建镜像时会被复制到沙箱镜像中。
