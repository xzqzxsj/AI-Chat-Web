"""沙箱容器管理：随服务启动创建、随服务停止关闭，所有用户共用一个容器。"""

from .manager import (
    bootstrap_ppt_master,
    ensure_user_dir,
    get_sandbox_backend,
    start_sandbox,
    stop_sandbox,
    sync_skills,
    user_dir_name,
)

__all__ = [
    "bootstrap_ppt_master",
    "ensure_user_dir",
    "get_sandbox_backend",
    "start_sandbox",
    "stop_sandbox",
    "sync_skills",
    "user_dir_name",
]
