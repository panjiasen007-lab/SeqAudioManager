"""CJK 字体子集化：把随包中文字体裁到「界面文案 + GB2312 常用字 + 拉丁」范围。

为什么这样做是安全的
--------------------
界面渲染有**字体回退链**（``fonts._UI_FALLBACKS``）：某个字在当前字体里缺失时，
Qt 会自动去链上下一款字体找字形，最终一定会落到系统字体（Windows 必带
「Microsoft YaHei」）。所以：

* 子集只影响「**哪个字体**画这个字」，不影响「能不能显示」；
* 用户曲库里出现生僻字（歌名/歌手）时，该字由系统雅黑渲染 —— 字形略有差异，
  不会变成豆腐块。

裁切范围取三层并集，比界面实际用字宽得多，留足增长余量：

1. 源码 + 文档里出现过的全部汉字（约 1989 个）；
2. **GB2312 全集 6763 字**（覆盖日常中文书写的 99.99%，包括用户曲库）；
3. ASCII + 常用标点 + 全角标点。

输出到 ``assets/fonts_subset/``，由 ``build.py`` 判断是否启用；
原字体文件保留在仓库里不删（授权与溯源需要）。
"""

from __future__ import annotations

import sys
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "assets" / "fonts"
DST = ROOT / "assets" / "fonts_subset"

#: 需要子集化的字体（CJK 三款）
TARGETS = (
    ("NotoSansSC-Regular.otf", "NotoSansSC-Regular.otf"),
    ("NotoSansSC-Bold.otf", "NotoSansSC-Bold.otf"),
    ("LXGWWenKai-Regular.ttf", "LXGWWenKai-Regular.ttf"),
    ("SmileySans-Oblique.ttf", "SmileySans-Oblique.ttf"),
)


def gb2312_chars() -> set[str]:
    """GB2312 全集（6763 个汉字 + 682 个符号）。"""
    out: set[str] = set()
    for high in range(0xB0, 0xF8):
        for low in range(0xA1, 0xFF):
            try:
                out.add(bytes([high, low]).decode("gb2312"))
            except UnicodeDecodeError:
                pass
    for high in range(0xA1, 0xAA):
        for low in range(0xA1, 0xFF):
            try:
                out.add(bytes([high, low]).decode("gb2312"))
            except UnicodeDecodeError:
                pass
    return out


def source_chars() -> set[str]:
    """源码与文档里出现过的全部汉字。"""
    out: set[str] = set()
    for f in list(Path(ROOT / "src").rglob("*.py")) + list(ROOT.glob("*.md")):
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        out.update(ch for ch in text if "\u3400" <= ch <= "\u9fff")
    return out


def build_charset() -> str:
    """合出最终字符集（去重排序）。"""
    ascii_all = {chr(c) for c in range(0x20, 0x7F)}
    punct = set(
        "　、。〃〈〉《》「」『』【】〔〕〖〗〝〞–—‘’‛“”„‟…‧﹏"
        "·×÷±≈≠≤≥∞°′″‰¥$€£©®™←↑→↓■□▲△▼▽◆◇○●★☆"
    )
    fullwidth = {chr(c) for c in range(0xFF01, 0xFF5F)}
    # 日文假名：日语界面需要（8 语言里有 ja）
    kana = {chr(c) for c in range(0x3041, 0x3097)} | {chr(c) for c in range(0x30A1, 0x30FB)}
    # 韩文：韩语界面（ko）
    hangul = {chr(c) for c in range(0xAC00, 0xD7A4)}
    # 西里尔：俄语界面（ru）
    cyrillic = {chr(c) for c in range(0x0400, 0x0460)}

    chars = (
        ascii_all | punct | fullwidth | kana | hangul | cyrillic
        | gb2312_chars() | source_chars()
    )
    return "".join(sorted(chars))


def subset_one(src: Path, dst: Path, text: str) -> tuple[int, int]:
    """对单个字体做子集化，返回 (原体积, 新体积)。"""
    options = subset.Options()
    options.layout_features = ["*"]          # 保留全部 OpenType 特性（连字、字距）
    options.name_IDs = ["*"]                 # 保留全部 name 记录（含版权与授权）
    options.name_legacy = True
    options.name_languages = ["*"]
    options.notdef_outline = True             # 保留 .notdef（缺字时的方框）
    options.recalc_bounds = True
    options.drop_tables = []                  # 不丢表
    options.desubroutinize = False            # OTF 的 CFF 子程序保留，体积更小

    font = TTFont(str(src), recalcBBoxes=False, recalcTimestamp=False)
    subsetter = subset.Subsetter(options=options)
    subsetter.populate(text=text)
    subsetter.subset(font)

    dst.parent.mkdir(parents=True, exist_ok=True)
    font.save(str(dst))
    font.close()
    return src.stat().st_size, dst.stat().st_size


def main() -> int:
    if not SRC.is_dir():
        print(f"字体目录不存在：{SRC}", file=sys.stderr)
        return 1

    text = build_charset()
    print(f"字符集大小：{len(text)} 个码位")
    print(f"  GB2312 汉字 {len(gb2312_chars())}，源码汉字 {len(source_chars())}")
    print()

    total_old = total_new = 0
    for src_name, dst_name in TARGETS:
        src = SRC / src_name
        if not src.exists():
            print(f"跳过（不存在）：{src_name}")
            continue
        dst = DST / dst_name
        try:
            old, new = subset_one(src, dst, text)
        except Exception as exc:  # noqa: BLE001 - 子集失败不该中断整批
            print(f"失败 {src_name}：{type(exc).__name__}: {exc}")
            continue
        total_old += old
        total_new += new
        print(
            f"{src_name:26s} {old / 1048576:6.2f} MB → {new / 1048576:5.2f} MB"
            f"  省 {(1 - new / old):5.1%}"
        )

    if total_old:
        print("-" * 62)
        print(
            f"{'合计':26s} {total_old / 1048576:6.2f} MB → {total_new / 1048576:5.2f} MB"
            f"  省 {(1 - total_new / total_old):5.1%}"
            f"（{(total_old - total_new) / 1048576:.2f} MB）"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
