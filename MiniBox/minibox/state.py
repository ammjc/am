"""持久化状态层：集中保存容器、镜像、网络与卷的元数据。

用 JSON 文件模拟 Docker 的元数据管理，目录结构：
    <home>/containers/<name>.json   容器配置与运行状态
    <home>/images/<tag>/            镜像（rootfs/ + config.json）
    <home>/logs/<name>.log          容器标准输出
    <home>/volumes/<name>/          数据卷
    <home>/networks/<name>.json     网络定义
    <home>/events.log               事件流（create/start/stop/die...）

home 目录优先级：环境变量 MINIBOX_HOME > root 用 /var/lib/minibox > 普通用户 ~/.local/share/minibox。
"""
import json
import os
import re
import tempfile
import uuid
from datetime import datetime

from .types import Record

_geteuid = getattr(os, "geteuid", lambda: -1)  # Windows 无 geteuid，给个兜底
DEFAULT_HOME = "/var/lib/minibox"


def home() -> str:
    """返回状态目录：环境变量优先，其次按是否 root 选择默认位置。"""
    h = os.environ.get("MINIBOX_HOME")
    if h:
        return os.path.abspath(h)
    if _geteuid() == 0:
        return DEFAULT_HOME
    return os.path.expanduser("~/.local/share/minibox")


def _d(*parts: str) -> str:
    """拼接状态目录下的子路径。"""
    for part in parts:
        if not part or part in (".", "..") or any(c in part for c in "/\\\0:"):
            raise ValueError("非法状态路径")
    return os.path.join(home(), *parts)


def init_dirs() -> None:
    """确保各元数据存储子目录存在。"""
    for d in ("containers", "images", "logs", "volumes", "networks"):
        os.makedirs(_d(d), exist_ok=True)


def now() -> str:
    """当前时间字符串，用于事件与更新时间戳。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def new_id() -> str:
    """生成 12 位十六进制短 ID，用作容器/镜像 ID。"""
    return uuid.uuid4().hex[:12]


def _atomic_write(path: str, text: str) -> None:
    """原子写：先写临时文件再 os.replace，避免中途崩溃留下半个损坏文件。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def event(action: str, target: str, detail: str = "") -> str:
    """追加一条事件到 events.log，供 `minibox events` 查看。"""
    init_dirs()
    line = f"{now()} {action} {target} {detail}".rstrip()
    with open(_d("events.log"), "a", encoding="utf-8") as f:
        f.write(line + "\n")
    return line


def events() -> list[str]:
    """读取全部事件行。"""
    path = _d("events.log")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [l.rstrip("\n") for l in f if l.strip()]


# ---------------- 容器 ----------------

def container_path(name: str) -> str:
    """某个容器元数据文件的路径。"""
    if not name or not all(c.isalnum() or c == "-" for c in name):
        raise ValueError("容器名只能包含字母、数字与连字符")
    return _d("containers", name + ".json")


def log_path(name: str) -> str:
    """某个容器日志文件（stdout/stderr 重定向到这里）的路径。"""
    return _d("logs", name + ".log")


def reserve_container(rec: Record) -> None:
    """同名并发仅允许一次原子登记，读者不会读到半份 JSON。"""
    init_dirs()
    rec["updated"] = now()
    dest = container_path(rec["name"])
    tmp = dest + "." + uuid.uuid4().hex
    try:
        _atomic_write(tmp, json.dumps(rec, ensure_ascii=False, indent=2))
        try:
            if os.name == "nt":
                os.rename(tmp, dest)  # Windows 的 rename 不覆盖现有目标
            else:
                os.link(tmp, dest)
        except FileExistsError as exc:
            raise RuntimeError(f"container already exists: {rec['name']}") from exc
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def save_container(rec: Record) -> Record:
    """保存容器记录，并更新 updated 时间戳。"""
    init_dirs()
    rec["updated"] = now()
    _atomic_write(container_path(rec["name"]), json.dumps(rec, ensure_ascii=False, indent=2))
    return rec


def load_container(name: str) -> Record | None:
    """读取容器记录；不存在或损坏返回 None。"""
    path = container_path(name)
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def list_containers() -> list[Record]:
    """列出所有容器的记录。"""
    init_dirs()
    out = []
    d = _d("containers")
    for f in sorted(os.listdir(d)):
        if not f.endswith(".json"):
            continue
        try:
            rec = load_container(f[:-5])
        except ValueError:
            continue
        if rec:
            out.append(rec)
    return out


def delete_container(name: str) -> bool:
    """删除容器元数据文件。"""
    p = container_path(name)
    if os.path.exists(p):
        os.unlink(p)
        return True
    return False


# ---------------- 镜像 ----------------

def image_dir(tag: str) -> str:
    """某个镜像的目录。

    把 tag 里对文件系统不友好的字符统一替换为 '_'：
    - '/' 避免形成嵌套路径；
    - ':' '\\\\' '*' '?' '"' '<' '>' '|' 是 Windows 文件名非法字符，
      替换后同一 tag 在 Linux 与 Windows 上得到一致的目录名，便于跨平台测试。
    """
    safe = re.sub(r'[/\\:*?"<>|]', "_", tag)
    if safe in ("", ".", ".."):
        raise ValueError("非法镜像名称")
    return _d("images", safe)


def save_image(tag: str, meta: Record) -> Record:
    """保存镜像元数据，自动补上 tag/创建时间/ID。"""
    init_dirs()
    d = image_dir(tag)
    os.makedirs(d, exist_ok=True)
    meta["tag"] = tag
    meta["created"] = meta.get("created", now())
    meta["id"] = meta.get("id", new_id())
    _atomic_write(os.path.join(d, "config.json"), json.dumps(meta, ensure_ascii=False, indent=2))
    return meta


def load_image(tag: str) -> Record | None:
    """读取镜像元数据；不存在或损坏返回 None。"""
    p = os.path.join(image_dir(tag), "config.json")
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def list_images() -> list[Record]:
    """列出所有镜像。"""
    init_dirs()
    out = []
    d = _d("images")
    for entry in sorted(os.listdir(d)):
        rec = load_image(entry)
        if rec:
            out.append(rec)
    return out


def delete_image(tag: str) -> bool:
    """删除整个镜像目录（含 rootfs）。"""
    import shutil
    d = image_dir(tag)
    if not os.path.isdir(d):
        return False
    shutil.rmtree(d)
    return True


# ---------------- 卷与网络 ----------------

def save_volume(name: str, meta: Record) -> Record:
    """创建/保存数据卷目录及元数据。"""
    init_dirs()
    d = _d("volumes", name)
    os.makedirs(d, exist_ok=True)
    meta["name"] = name
    _atomic_write(os.path.join(d, "meta.json"), json.dumps(meta, ensure_ascii=False))
    return meta


def list_volumes() -> list[str]:
    """列出所有数据卷名。"""
    init_dirs()
    return [n for n in sorted(os.listdir(_d("volumes"))) if os.path.isdir(_d("volumes", n))]


def delete_volume(name: str) -> bool:
    """删除数据卷目录。"""
    import shutil
    d = _d("volumes", name)
    if not os.path.isdir(d):
        return False
    shutil.rmtree(d)
    return True


def save_network(name: str, meta: Record) -> Record:
    """保存自定义网络定义。"""
    init_dirs()
    meta["name"] = name
    _atomic_write(_d("networks", name + ".json"), json.dumps(meta, ensure_ascii=False, indent=2))
    return meta


def list_networks() -> list[Record]:
    """列出所有自定义网络。"""
    init_dirs()
    out = []
    d = _d("networks")
    for f in sorted(os.listdir(d)):
        if f.endswith(".json"):
            try:
                with open(os.path.join(d, f), encoding="utf-8") as fh:
                    out.append(json.load(fh))
            except (OSError, ValueError):
                pass
    return out


def delete_network(name: str) -> bool:
    """删除网络定义文件。"""
    p = _d("networks", name + ".json")
    if os.path.exists(p):
        os.unlink(p)
        return True
    return False
