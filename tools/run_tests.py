#!/usr/bin/env python
"""按层分片跑全量测试，最后给出一张汇总表。

为什么要分片而不是一条 ``pytest tests/``
----------------------------------------
这套用例的耗时分布极不均匀：真实探测 ASIO 驱动、合成音频、开关声卡流的几条
用例占掉七成时间，而出错时的表现往往是「整轮没有任何输出、进程被 SIGTERM」——
分不清是挂死还是慢。分片之后，任何一片超时都能立刻定位到层，其余层照常有
结果，排查成本从「翻整轮日志」降到「看一行表」。

分片顺序按依赖方向由底向上：core → net → pipeline → player → ui。
下层红了就先停下，因为上层用例大量依赖下层的正确性，继续跑只会生产一堆派生
失败、把真正的根因埋掉（要全跑完看全貌就加 ``--keep-going``）。

``tests/test_core.py`` 是个例外：它一个文件同时覆盖 core / net / pipeline
三层。这里用 AST 反查每个 ``TestCase`` 的类体引用了哪一层模块，按类分派到
对应分片 —— 而不是维护一串手写类名，类改名或新增用例时不用回来改本脚本。
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

#: 仓库根：本脚本在 ``tools/`` 下，上一层就是根。
ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"

#: 分片顺序即依赖方向：下层先跑，红了就停。
LAYER_ORDER = ("core", "net", "pipeline", "player", "ui")

#: 源码层名（用于 AST 判定），与分片名同集合但语义是「被测代码所在层」。
_LAYERS = frozenset(LAYER_ORDER)

#: 文件名里看不出层、需显式归属的文件。
#:
#: 之所以显式列举而不靠通配：新增文件时强制有人**主动**决定它归哪一层，
#: 自动落到「其它」会让某层悄悄变慢、且分片失去定位意义。
EXTRA_LAYER: dict[str, str] = {
    "test_asio_backend.py": "player",
    "test_cue_hotfix.py": "pipeline",
    "test_dedup.py": "core",
    "test_dedup_qa.py": "core",
    "test_playlists.py": "core",
    "test_device_retry.py": "player",
    "test_device_watch.py": "player",
    "test_dsd_dop.py": "player",
    "test_output_backend_filter.py": "player",
    "test_action_bar.py": "ui",
    "test_track_table.py": "ui",
    "test_signal_refresh.py": "ui",
    "test_settings_wheel.py": "ui",
    "test_v181_acceptance.py": "ui",
    "test_v182.py": "ui",
    "test_v182_qa.py": "ui",
}

#: 默认并行度：只并行**不碰音频设备**的纯逻辑层。
#:
#: player 与 ui 层会真的开输出流、抢同一张声卡，并行只会互相 -9985 打断，
#: 是「越并行越慢且越红」的典型场景，所以它们永远独占串行跑。
#: core / net / pipeline 只做标签、网络打桩、CUE 切分，互不共享外部资源。
_PARALLEL_SAFE = frozenset({"core", "net", "pipeline"})

#: 一个文件覆盖多层、需要按类拆的文件。
SPLIT_FILES = ("test_core.py",)

#: 名字像用例、实际是独立脚本的文件（`python tests/xxx.py` 才跑）。
#: 留在分片里只会得到一个「no tests collected」的空跑，白占一次进程启动。
SCRIPT_ONLY = frozenset({"test_ui_flow.py"})

#: pytest 汇总行里的各项计数。pytest 的输出顺序不固定（失败在前还是通过在前
#: 取决于哪类结果先出现），因此逐项独立匹配，不假设排列顺序。
_COUNT_PATTERNS = {
    "passed": re.compile(r"(\d+) passed"),
    "failed": re.compile(r"(\d+) failed"),
    "errors": re.compile(r"(\d+) errors?"),
    "skipped": re.compile(r"(\d+) skipped"),
    "seconds": re.compile(r"in ([\d.]+)s"),
}


@dataclass
class ShardResult:
    """单个分片的执行结果 —— 汇总表的每一行。"""

    layer: str
    node_count: int = 0
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    seconds: float = 0.0
    returncode: int = 0
    timed_out: bool = False
    tail: str = ""

    @property
    def ok(self) -> bool:
        """分片是否通过：非零退出码、超时、任何 failed/error 都算失败。"""
        return (
            self.returncode == 0
            and not self.timed_out
            and not self.failed
            and not self.errors
        )

    @property
    def status_text(self) -> str:
        """汇总表「结果」列的中文文案。"""
        if self.timed_out:
            return "超时"
        if self.errors:
            return f"错误 {self.errors}"
        if self.failed:
            return f"失败 {self.failed}"
        if self.returncode != 0:
            return f"退出码 {self.returncode}"
        return "通过"


@dataclass
class Shard:
    """一个分片：层名 + 传给 pytest 的节点列表。"""

    layer: str
    nodes: list[str] = field(default_factory=list)


def _class_layer(node: ast.ClassDef) -> str:
    """反查用例类体引用了哪一层的模块，返回**最下游**那个。

    为什么取最下游而不是最底层：几乎每个用例类都会顺带 import ``core``
    （``Settings``、``Track`` 几乎人人要用），按最底层分派会把整份文件都
    塞进 core 分片，pipeline / net 分片反而空着，分片就失去定位意义。
    取最下游才对应「这条用例真正在验哪层的行为」。
    """
    referenced: set[str] = set()
    for child in ast.walk(node):
        module = ""
        if isinstance(child, ast.ImportFrom) and child.module:
            module = child.module
        elif isinstance(child, ast.Import):
            module = " ".join(alias.name for alias in child.names)
        parts = module.split(".")
        # 只认 ``seqaudio.<layer>`` 这一层的直接引用
        if len(parts) >= 2 and parts[0] == "seqaudio" and parts[1] in _LAYERS:
            referenced.add(parts[1])
    for layer in reversed(LAYER_ORDER):
        if layer in referenced:
            return layer
    return "core"


def _is_test_case(node: ast.ClassDef) -> bool:
    """判断类是否为 ``unittest.TestCase`` 后代（值得作为 pytest 节点）。

    只看基类名：本项目用例全部直接继承 ``unittest.TestCase``，偶尔有
    ``BaseWindowTest`` 这类中间基类，名字里也带 Test。真正要排除的是
    ``_FakeInfo`` 这种同文件的辅助类 —— 把它当节点传给 pytest 会让整片
    ``ERROR: not found`` 直接退出码 4，一条用例都跑不了。
    """
    if node.name.startswith("_"):
        return False
    for base in node.bases:
        name = ""
        if isinstance(base, ast.Name):
            name = base.id
        elif isinstance(base, ast.Attribute):
            name = base.attr
        if "Test" in name:
            return True
    # 只写 ``class Foo:`` 的辅助类不会有用例方法，靠上面就排除了
    return False


def _split_node_ids(filename: str) -> dict[str, list[str]]:
    """把 ``test_core.py`` 的用例类按层拆成 ``{层: ["test_core.py::Cls", ...]}``。

    解析失败返回空字典，由调用方退化成「整个文件算 core 层」——
    宁可少拆一个文件，也别让脚本自身抛错把整轮跑测卡死。
    """
    path = TESTS / filename
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError):
        return {}

    grouped: dict[str, list[str]] = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or not _is_test_case(node):
            continue
        layer = _class_layer(node)
        grouped.setdefault(layer, []).append(f"tests/{filename}::{node.name}")
    return grouped


def _layer_of(filename: str) -> str:
    """按文件名判定所属层（未见过的文件走这里）。"""
    if filename in EXTRA_LAYER:
        return EXTRA_LAYER[filename]
    if "player" in filename:
        return "player"
    if "ui" in filename:
        return "ui"
    return "core"


def build_shards() -> list[Shard]:
    """扫描 ``tests/`` 生成分片；只收 ``test_*.py`` 用例文件。"""
    shards = {layer: Shard(layer) for layer in LAYER_ORDER}
    for path in sorted(TESTS.glob("test_*.py")):
        name = path.name
        if name in SCRIPT_ONLY:
            continue
        if name in SPLIT_FILES:
            grouped = _split_node_ids(name)
            if grouped:
                for layer, nodes in grouped.items():
                    shards[layer].nodes.extend(nodes)
                continue
        shards[_layer_of(name)].nodes.append(f"tests/{name}")
    return [shards[layer] for layer in LAYER_ORDER if shards[layer].nodes]


def _run_pytest(nodes: list[str], timeout: float, extra: list[str]) -> tuple[str, int, bool]:
    """跑一次 pytest，返回 ``(合并输出, 退出码, 是否超时)``。"""
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *nodes, *extra]
    try:
        completed = subprocess.run(
            command,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return (completed.stdout or "") + (completed.stderr or ""), completed.returncode, False
    except subprocess.TimeoutExpired as expired:
        raw = expired.stdout or ""
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        return text, -1, True


def _parse_summary(output: str) -> dict[str, int | float]:
    """从输出尾部抠出各项计数与耗时。

    只在最后 30 行里找：进度点阵与用例名里也可能出现「1 passed」这类碎片，
    从头匹配会抓错行。汇总行的项目顺序随结果类型变化，所以逐项独立匹配，
    不能要求「passed 一定在最前」。
    """
    tail = "\n".join(output.strip().splitlines()[-30:])
    parsed: dict[str, int | float] = {}
    for key, pattern in _COUNT_PATTERNS.items():
        matches = pattern.findall(tail)
        if not matches:
            continue
        # 汇总行每项只出现一次；若有多处（如摘要区 + 明细区），取最后一个，
        # 它更靠近末尾的「N passed in Xs」总计行。
        value = matches[-1]
        parsed[key] = float(value) if key == "seconds" else int(value)
    return parsed


def _count_cases(nodes: list[str], timeout: float) -> int:
    """只收集不执行，拿到分片的用例总数（含后续会被 skip 的）。

    为什么单独收集而不从运行结果推算：超时的分片跑不出汇总行，那几行的
    「用例数」就会是 0，而「跑不到」和「没有用例」是两回事，报表必须能区分。
    """
    output, returncode, timed_out = _run_pytest(nodes, timeout, ["--collect-only"])
    if timed_out or returncode not in (0, 5):
        return 0
    for line in reversed(output.splitlines()):
        match = re.search(r"(\d+) tests? collected", line)
        if match:
            return int(match.group(1))
    return 0


def run_shard(shard: Shard, timeout: float, verbose: bool, workers: int = 0) -> ShardResult:
    """跑一个分片；``timeout`` 是整片的墙钟上限，不是单条用例上限。

    ``workers > 0`` 时用 xdist 在该分片内部并行 —— 只对 ``_PARALLEL_SAFE``
    里的纯逻辑层开放，调用方负责把关。
    """
    result = ShardResult(layer=shard.layer, node_count=_count_cases(shard.nodes, timeout))
    extra = ["-n", str(workers)] if workers > 0 else []
    started = time.monotonic()
    output, returncode, timed_out = _run_pytest(shard.nodes, timeout, extra)
    result.seconds = time.monotonic() - started
    result.returncode = returncode
    result.timed_out = timed_out

    counts = _parse_summary(output)
    result.passed = int(counts.get("passed", 0))
    result.failed = int(counts.get("failed", 0))
    result.errors = int(counts.get("errors", 0))
    result.skipped = int(counts.get("skipped", 0))
    result.tail = "\n".join(output.strip().splitlines()[-40:])

    if verbose or not result.ok:
        print(result.tail)
        print()
    return result


def print_report(results: list[ShardResult]) -> None:
    """打印中文汇总表（等宽对齐）。"""
    header = (
        f"{'分片':<10}{'用例数':>8}{'通过':>8}{'跳过':>8}{'失败':>8}"
        f"{'耗时(秒)':>12}  {'结果':<10}"
    )
    print()
    print("=" * len(header))
    print(header)
    print("-" * len(header))
    for result in results:
        print(
            f"{result.layer:<10}{result.node_count:>8}{result.passed:>8}"
            f"{result.skipped:>8}{result.failed + result.errors:>8}"
            f"{result.seconds:>12.1f}  {result.status_text:<10}"
        )
    print("-" * len(header))
    total_cases = sum(item.node_count for item in results)
    total_passed = sum(item.passed for item in results)
    total_skipped = sum(item.skipped for item in results)
    total_failed = sum(item.failed + item.errors for item in results)
    total_seconds = sum(item.seconds for item in results)
    # 退出码非零但计数全 0（收集失败、内部错误、超时）时不能显示「全部通过」：
    # 那正是最需要被看见的一类失败 —— 一条用例都没跑起来，计数自然全是 0。
    broken = [item.layer for item in results if not item.ok]
    if broken:
        verdict = f"异常分片 {len(broken)}"
    else:
        verdict = "全部通过"
    print(
        f"{'合计':<10}{total_cases:>8}{total_passed:>8}{total_skipped:>8}"
        f"{total_failed:>8}{total_seconds:>12.1f}  {verdict:<10}"
    )
    if broken:
        print(f"\n未通过的分片：{', '.join(broken)}")
        for item in results:
            if not item.ok:
                print(f"  [{item.layer}] {item.status_text}（退出码 {item.returncode}）")
    print("=" * len(header))


def main(argv: list[str] | None = None) -> int:
    """入口：分片依次执行，任一分片失败立即停止并返回非零。"""
    parser = argparse.ArgumentParser(
        description="按层分片跑音序管家全量测试（core/net/pipeline/player/ui）。",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=420.0,
        help="单个分片的墙钟上限（秒），默认 420。注意是整片耗时而非单条用例上限。",
    )
    parser.add_argument(
        "--layer",
        action="append",
        choices=[*LAYER_ORDER, "all"],
        help="只跑指定层，可重复；all 表示全部（默认）。",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="每个分片都打印原始输出（默认只在失败时打印尾部）。",
    )
    parser.add_argument(
        "--keep-going",
        action="store_true",
        help="某层失败后仍继续跑上层。默认遇错即停，避免派生失败掩盖根因。",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help=(
            "纯逻辑层（core/net/pipeline）内部的 xdist 并行进程数，默认 4。"
            "player 与 ui 层无论填什么都不并行：它们抢同一张声卡，并行只会互相打断。"
        ),
    )
    parser.add_argument(
        "extra",
        nargs="*",
        help="透传给 pytest 的参数（放在 -- 之后，如 -- -k musicbrainz）。",
    )
    args = parser.parse_args(argv)

    shards = build_shards()
    if args.layer and "all" not in args.layer:
        wanted = set(args.layer)
        shards = [shard for shard in shards if shard.layer in wanted]
    if not shards:
        print("没有找到任何可执行的测试分片。", file=sys.stderr)
        return 2

    extra = [item for item in args.extra if item != "--"]
    print(f"音序管家全量测试 · 共 {len(shards)} 个分片")
    for shard in shards:
        print(f"  {shard.layer:<10}{len(shard.nodes):>3} 个测试节点")

    results: list[ShardResult] = []
    for shard in shards:
        workers = args.workers if (args.workers > 0 and shard.layer in _PARALLEL_SAFE) else 0
        hint = f"，{workers} 进程并行" if workers else "，串行"
        print(f"\n>>> 开始 {shard.layer}（整片上限 {args.timeout:.0f} 秒{hint}）", flush=True)
        result = run_shard(shard, args.timeout, args.verbose, workers)
        results.append(result)
        print(f"<<< {shard.layer} {result.status_text}，用时 {result.seconds:.1f} 秒")
        if not result.ok and not args.keep_going:
            print(f"分片 {shard.layer} 未通过，停止后续分片（--keep-going 可继续）。")
            break

    print_report(results)
    return 0 if all(item.ok for item in results) else 1


if __name__ == "__main__":
    sys.exit(main())
