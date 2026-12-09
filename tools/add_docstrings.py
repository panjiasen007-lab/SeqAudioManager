"""批量补 docstring 的小工具：按「(类名, 函数名) → 文本」的字典精确插入。

为什么不用正则或逐行 Edit
------------------------
960 个待补点分布在 77 个文件里，逐个 Edit 会消耗大量往返；而正则替换
docstring 极易错位（尤其是已有 docstring 的函数、嵌套类、装饰器）。
这里走 AST：定位函数体第一个语句的行号，在该行前插入缩进正确的段落，
再整体写回。插入后立刻重解析，语法不过就直接报错，不会留下半坏的源文件。

用法
----
    python tools/add_docstrings.py docs.json

``docs.json`` 形如::

    {
      "src/seqaudio/core/model.py": {
        "class.method": "第一行摘要。\\n\\n详细说明……",
        "module_func": "……"
      }
    }

键是 ``类名.方法名``（模块级函数只写函数名）。已有 docstring 的函数会被
跳过，不会重复插入。
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def owner_map(tree: ast.Module) -> dict[int, str]:
    """函数节点 id → 所属类名（模块级函数为空串）。"""
    owners: dict[int, str] = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    owners[id(child)] = node.name
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owners[id(node)] = ""
    return owners


def indent_block(text: str, indent: str) -> list[str]:
    """把多行 docstring 正文包成缩进正确的三引号段落。"""
    body = text.split("\n")
    if len(body) == 1:
        return [f'{indent}"""{body[0]}"""']
    out = [f'{indent}"""{body[0]}']
    out.extend(f"{indent}{line}" if line.strip() else "" for line in body[1:])
    out.append(f'{indent}"""')
    return out


def apply_file(path: Path, docs: dict[str, str]) -> tuple[int, list[str]]:
    """给单个文件补 docstring，返回 (插入数量, 未命中的键)。

    键支持两种写法：

    * ``类名.方法名`` / ``函数名`` —— 按名字匹配（同名嵌套函数会全部命中）；
    * ``任意名字@行号`` —— 按 ``def`` 所在行号精确匹配，用于区分同名的嵌套
      函数（如九个闭包都叫 ``_run``，必须逐一定位）。
    """
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    owners = owner_map(tree)
    lines = src.splitlines()

    #: 行号 → 精确键（``...@123`` 形式）
    exact: dict[int, str] = {}
    for raw_key in docs:
        head, _, tail = raw_key.rpartition("@")
        if head and tail.isdigit():
            exact[int(tail)] = raw_key

    edits: list[tuple[int, list[str]]] = []
    used: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.lineno in exact:
            key = exact[node.lineno]
        else:
            owner = owners.get(id(node))
            key = f"{owner}.{node.name}" if owner else node.name
        if key not in docs:
            continue
        if ast.get_docstring(node):
            used.add(key)
            continue
        indent = " " * node.body[0].col_offset
        edits.append((node.body[0].lineno - 1, indent_block(docs[key], indent)))
        used.add(key)

    for at, block in sorted(edits, reverse=True):
        lines[at:at] = block

    new_src = "\n".join(lines) + "\n"
    # 立刻重解析：语法不过就不写盘，绝不留下半坏的文件
    ast.parse(new_src)
    path.write_text(new_src, encoding="utf-8")
    return len(edits), sorted(set(docs) - used)


def main(argv: list[str]) -> int:
    spec = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    total = 0
    for rel, docs in spec.items():
        path = ROOT / rel
        if not path.exists():
            print(f"跳过（不存在）：{rel}")
            continue
        count, missing = apply_file(path, docs)
        total += count
        note = f"，未命中 {missing}" if missing else ""
        print(f"{rel}: 补 {count} 处{note}")
    print(f"\n合计补 {total} 处")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
