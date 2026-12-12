"""沙箱容器管理：随服务启动创建、随服务停止关闭。

确保 Agent 所需的技能文件、Python 依赖和用户工作目录能在容器中准备好;
整个进程只有一个容器，所有用户共用;
用户之间靠工作目录隔离，每个用户在容器里有自己的 /workspace/<user_id> 目录。
"""

import io
import logging
import posixpath
import re
import shlex
import tarfile
import threading
import time
from typing import Optional, Set

from deepagents_opensandbox import OpensandboxBackend
from opensandbox.sync.sandbox import SandboxSync

from ..core.config import LOCAL_SKILLS_DIR

logger = logging.getLogger(__name__)

WORKSPACE_ROOT = "/workspace"

# 宿主机 skills/ 会同步到容器同一路径，模型 read_file 看到的路径和 execute 能跑的路径才是同一个。
# 技能里的脚本（html2pptx.js、thumbnail.py 等）因此可以直接执行。
SKILLS_ROOT = "/skills"

# 逐文件同步跳过的目录：ppt-master 有 13098 个文件，逐个上传会让启动卡十几分钟，
# 改走下面的 tar 打包同步（见 bootstrap_ppt_master）。
_SKIP_SKILL_DIRS = {"ppt-master"}

# ---- ppt-master 的运行期 bootstrap -------------------------------------------
# 镜像里 pypi.org 不通，但阿里云 PyPI 镜像通；且镜像自带 uv，不需要 apt 装 pip。
PPT_MASTER = "ppt-master"
PPT_MASTER_DIR = f"{SKILLS_ROOT}/{PPT_MASTER}"
PPT_MASTER_MARKER = f"{PPT_MASTER_DIR}/.bootstrap-ok"
PIP_MIRROR = "https://mirrors.aliyun.com/pypi/simple/"
PPT_MASTER_DEPS = (
    "PyYAML", "python-pptx", "XlsxWriter", "skia-pathops", "uharfbuzz",
    "mammoth", "markdownify", "ebooklib", "nbconvert", "numpy",
    "requests", "beautifulsoup4", "google-genai", "python-docx", "openpyxl", "xlrd",
)
# 打包结果在进程内缓存：容器重建时不必重新压缩 13k 个文件
_ppt_master_bundle: Optional[bytes] = None
# 后台 bootstrap：只跑一次，容器重建后重置
_bootstrap_lock = threading.Lock()
_bootstrap_started = False

# 字体源探测：阿里云 Ubuntu 镜像（uv 走 mirrors.aliyun.com 能通，说明这个域名可达）。
# -f 让 4xx/5xx 也返回非 0；-m 5 保证 DNS/TCP 卡住时 5 秒内放弃。
FONT_PROBE_CMD = (
    'curl -fsS -m 5 -o /dev/null '
    '"https://mirrors.aliyun.com/ubuntu/dists/'
    '$(. /etc/os-release 2>/dev/null; echo "${VERSION_CODENAME:-noble}")/Release"'
)

# 阿里云可达时：换掉镜像里的 archive/security/ports 源（只替换这三种默认地址，
# 内网自建镜像不受影响），再 update + 装字体。整体套 timeout，DNS 卡住也能退出。
FONT_INSTALL_CMD = (
    'for f in /etc/apt/sources.list /etc/apt/sources.list.d/*.sources '
    '/etc/apt/sources.list.d/*.list; do '
    '[ -f "$f" ] || continue; '
    'sed -i '
    '-e "s|http://archive.ubuntu.com/ubuntu|https://mirrors.aliyun.com/ubuntu|g" '
    '-e "s|http://security.ubuntu.com/ubuntu|https://mirrors.aliyun.com/ubuntu|g" '
    '-e "s|http://ports.ubuntu.com/ubuntu-ports|https://mirrors.aliyun.com/ubuntu-ports|g" '
    '"$f"; '
    'done; '
    'export DEBIAN_FRONTEND=noninteractive; '
    'timeout 90 apt-get -o Acquire::http::Timeout=8 -o Acquire::https::Timeout=8 '
    '-o Acquire::Retries=0 update -qq && '
    'timeout 120 apt-get -o Acquire::http::Timeout=8 -o Acquire::https::Timeout=8 '
    '-o Acquire::Retries=0 install -y -qq --no-install-recommends fonts-wqy-zenhei'
)

# 阿里云不可达时的退路：镜像自带的源可能是内网镜像，直接用、不换源。
FONT_INSTALL_FALLBACK_CMD = (
    'export DEBIAN_FRONTEND=noninteractive; '
    'timeout 60 apt-get -o Acquire::http::Timeout=8 -o Acquire::https::Timeout=8 '
    '-o Acquire::Retries=0 install -y -qq --no-install-recommends fonts-wqy-zenhei'
)


# 用户标识同时是容器内的目录名，所以只接受安全字符；不合法直接报错，绝不做
# 字符替换——把非法字符换成 "_" 会让不同用户（如 "张三" 和 "李四"）落到同一个目录里。
# 前端输入框做了同样的限制，这里是服务端的兜底。
USER_ID_RULE = "用户标识只能用字母、数字、下划线、中划线或点，以字母或数字开头，最长 32 个字符"
_USER_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,31}")

_sandbox: Optional[SandboxSync] = None
_backend: Optional[OpensandboxBackend] = None
_ensured_dirs: Set[str] = set()


def start_sandbox(image: str) -> None:
    """创建进程唯一的容器；失败直接抛给调用方，让服务启动失败。"""
    global _sandbox, _backend
    logger.info(f"Sandbox: creating container from {image} ...")
    # timeout=None：容器不设 TTL，由进程显式 kill（SDK 默认 10 分钟，到期后
    # 服务端会直接删容器，而创建时固化的 execd endpoint 随即失效）。
    sandbox = SandboxSync.create(image, timeout=None)
    _sandbox = sandbox
    _backend = OpensandboxBackend(sandbox=sandbox)
    logger.info(f"Sandbox: container {sandbox.id} ready.")
    # 技能脚本要在容器里跑，容器启动后同步一份。失败只让技能不可用，
    # 不该拖垮整个服务，所以只记日志不抛。
    try:
        sync_skills()
    except Exception as e:
        logger.error(f"Sandbox: syncing skills failed: {e}", exc_info=True)
    # ppt-master 的 bootstrap（上传解压 + 装字体 + 装 Python 依赖）要几分钟。
    # 这段时间必须让 uvicorn 先把端口监听起来，否则浏览器连不上 8088——uvicorn 是
    # 先跑完 lifespan 才 bind 的。所以放后台线程，接口立即可用。
    _start_bootstrap_worker()


def _start_bootstrap_worker() -> None:
    """幂等启动后台 bootstrap 线程。"""
    global _bootstrap_started
    with _bootstrap_lock:
        if _bootstrap_started:
            return
        _bootstrap_started = True
    logger.info("Sandbox: ppt-master 预装在后台进行，接口已可用")
    threading.Thread(
        target=_bootstrap_worker,
        name="ppt-master-bootstrap",
        daemon=True,
    ).start()


def _bootstrap_worker() -> None:
    try:
        bootstrap_ppt_master()
    except Exception as e:
        logger.error(f"Sandbox: ppt-master bootstrap failed: {e}", exc_info=True)


def stop_sandbox() -> None:
    """销毁容器（幂等）。"""
    global _sandbox, _backend, _bootstrap_started
    sandbox = _sandbox
    _sandbox = None
    _backend = None
    _bootstrap_started = False
    _ensured_dirs.clear()
    if sandbox is None:
        return
    for step in ("kill", "close"):
        try:
            getattr(sandbox, step)()
        except Exception as e:
            logger.warning(f"Sandbox: {step} failed: {e}")
    logger.info("Sandbox: container closed.")


def get_sandbox_backend() -> Optional[OpensandboxBackend]:
    return _backend


def _skill_files() -> list:
    """收集要同步进容器的技能文件，返回 [(容器内路径, 字节)]。"""
    root = LOCAL_SKILLS_DIR
    if not root.is_dir():
        return []
    files = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel.split("/", 1)[0] in _SKIP_SKILL_DIRS:
            continue
        files.append((f"{SKILLS_ROOT}/{rel}", path.read_bytes()))
    return files


def sync_skills() -> None:
    """把宿主机 skills/ 同步到容器 /skills（幂等，容器重建后重跑）。"""
    backend = _backend
    if backend is None:
        return
    files = _skill_files()
    if not files:
        logger.info("Sandbox: 没有需要逐文件同步的技能（走 bootstrap 的目录已跳过）")
        return
    dirs = sorted({posixpath.dirname(p) for p, _ in files})
    resp = backend.execute("mkdir -p " + " ".join(shlex.quote(d) for d in dirs))
    if resp.exit_code:
        raise RuntimeError(f"创建容器内技能目录失败: {resp.output}")
    responses = backend.upload_files(files)
    failed = [r.path for r in responses if r.error]
    if failed:
        raise RuntimeError(
            f"同步技能文件失败 {len(failed)}/{len(files)} 个，首个: {failed[0]}"
        )
    logger.info(f"Sandbox: {len(files)} 个技能文件已同步到 {SKILLS_ROOT}")


def _ppt_master_tarball() -> Optional[bytes]:
    """把 skills/ppt-master 打成一个 tar.gz（进程内缓存），返回字节。"""
    global _ppt_master_bundle
    if _ppt_master_bundle is not None:
        return _ppt_master_bundle

    root = LOCAL_SKILLS_DIR / PPT_MASTER
    if not root.is_dir():
        logger.warning(f"Sandbox: 本地没有 {root}，跳过 ppt-master bootstrap")
        return None

    started = time.monotonic()
    buf = io.BytesIO()
    count = 0
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=6) as tf:
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            tf.add(path, arcname=f"{PPT_MASTER}/{path.relative_to(root).as_posix()}")
            count += 1
    _ppt_master_bundle = buf.getvalue()
    logger.info(
        f"Sandbox: 打包 {count} 个技能文件，{len(_ppt_master_bundle) / 1024 / 1024:.1f} MB，"
        f"用时 {time.monotonic() - started:.1f}s"
    )
    return _ppt_master_bundle


def _run(backend: OpensandboxBackend, cmd: str, *, timeout: int = 600) -> int:
    """执行命令并返回退出码；None（拿不到状态）按失败处理。"""
    resp = backend.execute(cmd, timeout=timeout)
    return -1 if resp.exit_code is None else resp.exit_code


def bootstrap_ppt_master() -> None:
    """容器启动后把 ppt-master 灌进去：技能树 + 中文字体 + Python 依赖。

    不做镜像改造的前提下，这三件事只能运行时做。整体约 2~3 分钟，失败只记日志，
    ppt-master 用不了但服务照常起。
    """
    backend = _backend
    if backend is None:
        return
    if _run(backend, f"test -f {shlex.quote(PPT_MASTER_MARKER)}") == 0:
        logger.info("Sandbox: ppt-master 已就绪，跳过 bootstrap")
        return

    started = time.monotonic()

    # 1) 技能树：13k 文件走 tar 一次性上传，不能逐文件传
    if _run(backend, f"test -f {shlex.quote(PPT_MASTER_DIR + '/SKILL.md')}") != 0:
        bundle = _ppt_master_tarball()
        if bundle is None:
            return
        resp = backend.upload_files([("/tmp/ppt-master.tar.gz", bundle)])[0]
        if resp.error:
            raise RuntimeError(f"上传 ppt-master 打包失败: {resp.error}")
        code = _run(
            backend,
            f"mkdir -p {shlex.quote(SKILLS_ROOT)} && "
            f"tar -xzf /tmp/ppt-master.tar.gz -C {shlex.quote(SKILLS_ROOT)} && "
            f"rm -f /tmp/ppt-master.tar.gz",
            timeout=300,
        )
        if code != 0:
            raise RuntimeError("解压 ppt-master 失败")
        logger.info("Sandbox: ppt-master 技能树已解压到 %s", PPT_MASTER_DIR)

    # 2) 中文字体：它用 uharfbuzz 做文字 shaping，容器里没有 CJK 字体会量错字宽。
    #    字体包只有十几 MB，装不动的原因不是慢，是容器连不上 Ubuntu 源——
    #    DNS/TCP 被丢包时进程会一直等，http::Timeout 管不了这一段。
    #    流程：5 秒探测阿里云 → 通就换源装；不通就用镜像自带源试一次；都不行就跳过。
    if _run(backend, "fc-list :lang=zh 2>/dev/null | grep -q .") != 0:
        logger.info("Sandbox: 安装中文字体 ...")
        if _run(backend, FONT_PROBE_CMD, timeout=30) == 0:
            code = _run(backend, FONT_INSTALL_CMD, timeout=360)
        else:
            logger.info("Sandbox: 阿里云镜像不可达，改试镜像自带的 apt 源")
            code = _run(backend, FONT_INSTALL_FALLBACK_CMD, timeout=120)
        if code != 0:
            logger.warning(
                "Sandbox: 中文字体安装失败，跳过（PPT 仍可生成，中文版面字宽可能偏差）"
            )
        else:
            logger.info("Sandbox: 中文字体已安装")

    # 3) Python 依赖：镜像自带 uv，走阿里云 PyPI 镜像（pypi.org 在容器里不通）
    deps = " ".join(PPT_MASTER_DEPS)
    logger.info("Sandbox: 安装 ppt-master 的 Python 依赖 ...")
    code = _run(
        backend,
        f"uv pip install --system --break-system-packages -q "
        f"--index-url {shlex.quote(PIP_MIRROR)} {deps}",
        timeout=900,
    )
    if code != 0:
        raise RuntimeError("uv 安装 ppt-master 依赖失败")

    code = _run(
        backend,
        "python3 -c 'import pptx, uharfbuzz, pathops, numpy, yaml, xlsxwriter'",
    )
    if code != 0:
        raise RuntimeError("ppt-master 依赖导入失败")

    backend.execute(f"touch {shlex.quote(PPT_MASTER_MARKER)}")
    logger.info(
        f"Sandbox: ppt-master bootstrap 完成，用时 {time.monotonic() - started:.1f}s"
    )


def user_dir_name(user_id: str) -> str:
    """校验用户标识并返回目录名；不合法抛 ValueError。"""
    if not _USER_ID_RE.fullmatch(user_id or ""):
        raise ValueError(f"非法的用户标识 {user_id!r}：{USER_ID_RULE}")
    return user_id


def ensure_user_dir(user_id: str) -> str:
    """返回用户的工作目录（容器内绝对路径），不存在则创建。"""
    path = f"{WORKSPACE_ROOT}/{user_dir_name(user_id)}"
    if path in _ensured_dirs:
        return path

    backend = _backend
    if backend is None:
        raise RuntimeError("沙箱未启动")
    resp = backend.execute(f"mkdir -p {shlex.quote(path)}")
    if resp.exit_code:
        raise RuntimeError(f"创建沙箱目录失败: {path}: {resp.output}")
    _ensured_dirs.add(path)
    return path
