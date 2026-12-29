#!/usr/bin/env python3
"""给函数签名批量加类型注解的辅助脚本（只改 def 行，保留注释与格式）。

用法：
    python deploy/add_type_hints.py <目标文件> <注解映射JSON>

注解映射 JSON 格式：
    {
      "函数名": {"args": {"参数名": "类型表达式"}, "return": "返回类型"}
    }

实现要点：
- 用 AST 定位每个函数 def 所在的「行号 + 参数列位置」，但不 ast.unparse 整个文件
  （那会丢掉所有中文注释）。只在定位到的 def 行上做精确文本替换。
- 落盘前用「剥离注解/docstring 后的 AST 指纹」比对，确保逻辑一字未改。
"""
from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path
from typing import Any


def strip_annotations_and_docs(tree: ast.AST) -> ast.AST:
    """剥离 docstring 与类型注解，返回用于逻辑指纹比对的新树。"""
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                if isinstance(body[0].value.value, str):
                    node.body = body[1:]
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            node.returns = None
            for arg in list(node.args.args) + list(node.args.kwonlyargs):
                arg.annotation = None
            if node.args.vararg:
                node.args.vararg.annotation = None
            if node.args.kwarg:
                node.args.kwarg.annotation = None
    return tree


def fingerprint(source: str) -> str:
    """返回源码的「逻辑指纹」：剥离 docstring/注解后的 AST。"""
    return ast.dump(strip_annotations_and_docs(ast.parse(source)), include_attributes=False)


def build_signature_edits(
    source: str, mapping: dict[str, dict[str, Any]]
) -> dict[int, str]:
    """计算每处需要替换的 def 行号 -> 新行文本。

    只处理单行 def（多行签名跳过，由人工处理），避免破坏格式。
    """
    lines = source.split("\n")
    tree = ast.parse(source)
    edits: dict[int, str] = {}

    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        spec = mapping.get(node.name)
        if not spec:
            continue
        # 跳过已有注解或装饰器多行的复杂情况：只处理签名恰好在一行的函数
        lineno = node.lineno - 1
        original_line = lines[lineno]
        if "def " not in original_line or not original_line.rstrip().endswith(":"):
            print(f"[跳过] {node.name}: 签名非单行或含复杂格式", file=sys.stderr)
            continue

        # 匹配 def name(...) 里的参数区
        m = re.match(r"^(\s*)(async\s+)?def\s+" + re.escape(node.name) + r"\s*\((.*)\)\s*(->\s*[^:]+)?\s*:$", original_line)
        if not m:
            print(f"[跳过] {node.name}: 无法解析签名行", file=sys.stderr)
            continue
        indent, async_kw, params_str, existing_ret = m.group(1), m.group(2) or "", m.group(3), m.group(4)

        # 逐个参数追加注解
        arg_map: dict[str, str] = spec.get("args", {})
        if arg_map:
            new_params = []
            for raw in params_str.split(","):
                part = raw.strip()
                if not part or part in ("self", "cls", "*", "/"):
                    new_params.append(raw)
                    continue
                # 去掉默认值，取参数名
                name_part = part.split("=")[0].strip().lstrip("*")
                if name_part in arg_map and ":" not in part:
                    anno = arg_map[name_part]
                    if "=" in part:
                        pname, default = part.split("=", 1)
                        new_params.append(f"{pname.strip()}: {anno} ={default.strip()}")
                    else:
                        new_params.append(f"{part}: {anno}")
                else:
                    new_params.append(raw.strip())
            params_str = ", ".join(new_params)

        ret = spec.get("return")
        ret_str = f" -> {ret}" if ret and not existing_ret else (existing_ret or "")
        new_line = f"{indent}{async_kw}def {node.name}({params_str}){ret_str}:"
        edits[lineno] = new_line
    return edits


def main() -> int:
    """命令行入口。"""
    if len(sys.argv) != 3:
        print("用法: add_type_hints.py <目标文件> <注解映射JSON>", file=sys.stderr)
        return 2
    target = Path(sys.argv[1])
    mapping = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    original = target.read_text(encoding="utf-8")
    before_fp = fingerprint(original)

    lines = original.split("\n")
    edits = build_signature_edits(original, mapping)
    for lineno, new_line in edits.items():
        lines[lineno] = new_line
    new_source = "\n".join(lines)

    if fingerprint(new_source) != before_fp:
        print(f"[失败] {target}: 逻辑指纹不一致，拒绝落盘", file=sys.stderr)
        return 1
    target.write_text(new_source, encoding="utf-8")
    print(f"[OK] {target.name}: 已加 {len(edits)} 处注解，逻辑指纹校验通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
