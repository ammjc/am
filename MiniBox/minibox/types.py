"""跨模块复用的类型别名。

集中放置类型定义，避免每个模块重复 import typing 里的一长串名字。
这些别名只用于静态标注，运行时无副作用。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Union

# 容器/镜像/卷的元数据都是 JSON 反序列化出来的字典，键为 str、值为任意 JSON 类型。
JSONValue = Union[str, int, float, bool, None, List[Any], Dict[str, Any]]
Record = Dict[str, Any]

# argparse 解析出的命名空间对象（属性动态，用 Any 兜底）。
Namespace = Any

# CLI 命令统一返回退出码（0 成功，非 0 失败）。
ExitCode = int

__all__ = ["Any", "JSONValue", "Record", "Namespace", "ExitCode", "Optional"]
