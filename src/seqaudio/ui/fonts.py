"""字体：注册随包的开源字体，并提供可选的界面/等宽字体。

为什么必须在运行时注册
--------------------
随包字体（``assets/fonts``）没有装到系统里。QSS 里写 ``font-family: "Noto Sans SC"``
只有在字体已注册后才会命中，否则会静默回退到系统默认字体 —— 界面看起来
"没生效"，其实只是没注册。

授权
----
* Noto Sans SC — SIL Open Font License 1.1
* 霞鹜文楷 LXGW WenKai — SIL Open Font License 1.1
* 得意黑 Smiley Sans — SIL Open Font License 1.1
* Inter — SIL Open Font License 1.1
* IBM Plex Sans — SIL Open Font License 1.1
* JetBrains Mono — SIL Open Font License 1.1
* Fira Code — SIL Open Font License 1.1
* Cascadia Code — SIL Open Font License 1.1

全部允许随软件分发与商用，唯一要求是保留授权声明（见 ``assets/fonts/OFL-*.txt``）。

用户还可以把自己的字体丢进 ``data/fonts/``，启动时一并注册。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from PySide6.QtGui import QFont, QFontDatabase

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class FontChoice:
    id: str
    name: str
    family: str
    category: str
    license: str = "SIL OFL 1.1"
    cjk: bool = True


#: 8 款随包开源字体（v1.8.2 起精简）：5 款界面字体（2 款中文 + 3 款西文）
#: + 3 款等宽字体。西文字体不含中文字形，QSS/字体族会自动回退到 Noto Sans SC。
UI_CHOICES: tuple[FontChoice, ...] = (
    FontChoice("noto", "思源黑体 / Noto Sans SC", "Noto Sans SC", "中文无衬线"),
    FontChoice("wenkai", "霞鹜文楷", "LXGW WenKai", "中文楷体"),
    FontChoice("smiley", "得意黑", "Smiley Sans", "中文展示"),
    FontChoice("inter", "Inter", "Inter", "UI", cjk=False),
    FontChoice("plex_sans", "IBM Plex Sans", "IBM Plex Sans", "UI", cjk=False),
)

#: 可选的等宽字体（数据列/路径/规格）。
MONO_CHOICES: tuple[FontChoice, ...] = (
    FontChoice("jetbrains", "JetBrains Mono", "JetBrains Mono", "Mono", cjk=False),
    FontChoice("fira_code", "Fira Code", "Fira Code", "Mono ligatures", cjk=False),
    FontChoice("cascadia", "Cascadia Code", "Cascadia Code", "Mono ligatures", cjk=False),
)

DEFAULT_UI = "noto"
DEFAULT_MONO = "jetbrains"
DEFAULT_SCALE = 1.0
MIN_SCALE = 0.85
MAX_SCALE = 1.35

_UI_FALLBACKS = (
    "Noto Sans SC",
    "Source Han Sans SC",
    "Microsoft YaHei UI",
    "Microsoft YaHei",
    "Segoe UI",
)
_MONO_FALLBACKS = ("Cascadia Mono", "Consolas", "Noto Sans SC")

_FONT_SUFFIXES = {".ttf", ".otf", ".ttc", ".otc"}

_loaded = False
_ui_choice: FontChoice = UI_CHOICES[0]
_mono_choice: FontChoice = MONO_CHOICES[0]
_scale = DEFAULT_SCALE


def _font_dirs() -> list[Path]:
    """按优先级列出要扫描的字体目录。

    顺序即优先级，同名文件先注册的胜出（Qt 以后注册的为准，故子集目录在前）：

    1. ``assets/fonts_subset`` —— 裁过的中文字体（体积约为原版 1/3）；
    2. ``assets/fonts`` —— 完整字体（仓库里保留原文件，便于溯源与重新子集）；
    3. EXE 同级 ``assets/fonts`` —— 绿色版可能自己放了资源；
    4. ``data/fonts`` —— 用户自备字体。

    子集化只影响「哪个字体画这个字」，不影响能否显示：缺字时 Qt 沿
    ``_UI_FALLBACKS`` 回退到系统字体（Windows 必带雅黑）。
    """
    from ..core import paths

    dirs: list[Path] = []
    for name in ("fonts_subset", "fonts"):
        bundled = paths.asset_path(name)
        if bundled is not None and bundled.is_dir():
            dirs.append(bundled)
    # 绿色版可能把资源放在 EXE 同级的 assets/ 下
    for name in ("fonts_subset", "fonts"):
        local = paths.app_dir() / "assets" / name
        if local.is_dir() and local not in dirs:
            dirs.append(local)
    user = paths.data_dir() / "fonts"
    if user.is_dir():
        dirs.append(user)
    return dirs


def _iter_font_files(directory: Path) -> Iterable[Path]:
    """逐个产出目录里的字体文件（按文件名排序）。

    ``sorted(directory.iterdir())`` 的排序是**必须的**：``iterdir`` 的顺序由文件系统决定，同一堆字体在不同机器上会以不同顺序注册，而注册顺序影响 ``QFontDatabase`` 在重名字族里挑哪一个 —— 表现为「同一个版本在两台电脑上渲染出的字形略有不同」。

    整体包在 ``try/except OSError`` 里**但生成器内部**：目录读不了（权限、被删除）时既要吞掉异常又不能让调用方拿到半个列表。注意 ``yield`` 在 ``try`` 内、``log`` 在 ``except`` 里 —— 这样「读到一半失败」会保留已产出的文件，而不是让整个注册流程作废。
    """
    try:
        for entry in sorted(directory.iterdir()):
            if entry.suffix.lower() in _FONT_SUFFIXES and entry.is_file():
                yield entry
    except OSError as exc:
        log.debug("读取字体目录失败 %s：%s", directory, exc)


def load_application_fonts() -> dict[str, str]:
    """注册所有随包/用户字体，返回 ``{"ui": 家族名, "mono": 家族名}``。

    同名文件只注册第一个（目录顺序即优先级，见 :func:`_font_dirs`）。
    这一条很关键：``fonts_subset`` 与 ``fonts`` 里都有
    ``NotoSansSC-Regular.otf``，两份都注册会让每个字族的字形表在内存里
    存双份，白白多占 30 MB 左右，而效果完全一样。
    """
    global _loaded
    if _loaded:
        return {"ui": _ui_choice.family, "mono": _mono_choice.family}

    registered: list[str] = []
    seen: set[str] = set()
    for directory in _font_dirs():
        for font_file in _iter_font_files(directory):
            key = font_file.name.lower()
            if key in seen:
                continue
            seen.add(key)
            font_id = QFontDatabase.addApplicationFont(str(font_file))
            if font_id < 0:
                log.warning("字体注册失败：%s", font_file.name)
                continue
            for family in QFontDatabase.applicationFontFamilies(font_id):
                registered.append(family)

    log.info(
        "字体就绪：UI=%s 等宽=%s（注册 %d 个字族，扫描 %d 个文件）",
        _ui_choice.family,
        _mono_choice.family,
        len(set(registered)),
        len(seen),
    )
    _loaded = True
    return {"ui": _ui_choice.family, "mono": _mono_choice.family}


def _choice_or_default(choices: tuple[FontChoice, ...], font_id: str) -> FontChoice:
    """按 id 找字体选项，找不到就用第一个。

    回退而不是报错：``configure()`` 的 ``ui_id`` 来自用户设置，而设置可能来自旧版本（里面写着已下线的字体 id）或被手改。此时退回 ``choices[0]``（默认字体）能正常启动，抛 ``KeyError`` 就等于「换个设置就再也打不开软件」。

    ``choices[0]`` 依赖 ``UI_CHOICES`` / ``MONO_CHOICES`` 非空 —— 这两个常量是模块里写死的，不可能是空元组。
    """
    for choice in choices:
        if choice.id == font_id:
            return choice
    return choices[0]


def configure(ui_id: str = DEFAULT_UI, mono_id: str = DEFAULT_MONO, scale: float = DEFAULT_SCALE) -> None:
    """选择字体与字号倍率（由设置加载后调用）。"""
    global _ui_choice, _mono_choice, _scale
    _ui_choice = _choice_or_default(UI_CHOICES, ui_id)
    _mono_choice = _choice_or_default(MONO_CHOICES, mono_id)
    try:
        _scale = min(MAX_SCALE, max(MIN_SCALE, float(scale)))
    except (TypeError, ValueError):
        _scale = DEFAULT_SCALE


def current_ui_id() -> str:
    """当前选中的界面字体 id（不返回 ``FontChoice`` 对象）。

    返回值而非对象：这个 id 要写回 ``Settings``、要显示在下拉框里，两处都只需要字符串。返回对象会让调用方多写一层 ``.id``，而且一旦有人把对象存进设置就破坏了可序列化性。
    """
    return _ui_choice.id


def current_mono_id() -> str:
    """当前选中的等宽字体 id。

    与 ``current_ui_id`` 分开是因为两套字体各自独立选：界面字体追求好看，等宽字体追求数字列对齐，用户可能只改其中一个。
    """
    return _mono_choice.id


def current_scale() -> float:
    """当前字号倍率（已钳制在 ``MIN_SCALE..MAX_SCALE`` 之间）。

    返回值而不是让调用方自己乘：倍率的钳制只在 ``configure`` 里做一次，这里读到的必然是合法值 —— 这样所有绘制点用 ``scale_px`` 时不需要各自再判边界。
    """
    return _scale


def scale_px(pixel_size: int) -> int:
    """把设计稿像素值按倍率换算成实际像素（**并保证不小于 8**）。

    ``max(8, ...)`` 这个下限是硬性的：倍率调到 0.75 时，10 px 的小字会变成 7.5 → ``round`` 成 8 或 7。7 px 的汉字已经糊成一团墨点，而比 8 更小的值在多数 DPI 下根本无法辨认。宁可让最小字号略微破坏「严格等比」，也不能让它不可读。

    ``round`` 而非 ``int``：``int`` 是截断，1.5 倍率下所有尺寸都系统性偏小一点点，累积起来整个界面会显得比设计稿紧。
    """
    return max(8, round(pixel_size * _scale))


def _quote_family(family: str) -> str:
    """字体族名含空格时加双引号（CSS 语法要求）。

    ``"Segoe UI"`` 必须带引号，否则 CSS 会把它解析成两个族名（``Segoe`` 和 ``UI``）然后两个都找不到。而 ``NotoSansSC`` 这种无空格的加引号虽然也能用，但会让 QSS 字符串更难看，所以按需加。
    """
    return f'"{family}"' if " " in family else family


def _stack(primary: str, fallbacks: Iterable[str]) -> str:
    """拼 CSS ``font-family`` 回退栈（主字体 + 若干回退 + 通用族）。

    三个处理：

    * ``family != primary`` 去重 —— 回退表里若恰好写了主字体，重复项不影响结果但会让栈变长；
    * 最后追加通用族：主字体是等宽（``JetBrains Mono``）时收 ``monospace``，否则收 ``sans-serif``。这一步是**兜底中的兜底** —— 连回退表里的字体也没一个存在时（用户系统极简），至少让 Qt 用系统默认而不是渲染成方框；
    * 每个族名过 ``_quote_family``。

    为什么需要回退栈：随包的字体是**子集化**的（只含常用汉字），遇到生僻字时 Qt 必须往后找能显示它的系统字体。没有回退栈就会看到「一个字是方块」。
    """
    families = [primary]
    for family in fallbacks:
        if family and family != primary:
            families.append(family)
    families.append("sans-serif" if primary != "JetBrains Mono" else "monospace")
    return ", ".join(_quote_family(f) for f in families)


def ui_css() -> str:
    """QSS 用的界面字体族（带中文/系统回退）。"""
    return _stack(_ui_choice.family, _UI_FALLBACKS)


def mono_css() -> str:
    """QSS 用的数据/等宽字体族。"""
    return _stack(_mono_choice.family, _MONO_FALLBACKS)


def ui_family() -> str:
    """当前界面字体的族名（不含回退栈）。

    与 ``ui_css`` 的区别：``ui_css`` 给 QSS 用（带回退），这个给 ``QFont`` 用（``QFont`` 有自己的 ``setFamilies`` 机制，把 CSS 那段字符串塞进去会被当成一个族名）。
    """
    return _ui_choice.family


def ui_font(pixel_size: int = 13, bold: bool = False) -> QFont:
    """构造界面用的 ``QFont``（像素字号已按倍率换算）。

    ``setFamilies([主字体, *回退])`` 而不是 ``setFamily(主字体)``：
    ``setFamily`` 只有一个名字，生僻字没有后备；``setFamilies`` 让 Qt
    按顺序尝试，与 CSS 回退栈等价。

    ``setPixelSize`` 而非 ``setPointSize``：像素字号在不同 DPI/缩放下行为
    可预测（配合 ``scale_px`` 手动换算），而点值字号由系统 DPI 二次换算，
    会和设计的 2K 稿对不上。

    ``PreferFullHinting``：中文小字号下全量 hinting 能让笔画对齐像素网格，
    明显更清晰。代价是渲染稍慢，但这个字体的总用量只有几十个标签，
    不构成瓶颈。
    """
    font = QFont(_ui_choice.family)
    font.setFamilies([_ui_choice.family, *_UI_FALLBACKS])
    font.setPixelSize(scale_px(pixel_size))
    font.setBold(bold)
    font.setHintingPreference(QFont.PreferFullHinting)
    return font


def mono_font(pixel_size: int = 12, bold: bool = False) -> QFont:
    """构造等宽字体。数据列纵向对齐靠它。"""
    font = QFont(_mono_choice.family)
    font.setFamilies([_mono_choice.family, *_MONO_FALLBACKS])
    font.setStyleHint(QFont.Monospace)
    font.setPixelSize(scale_px(pixel_size))
    font.setBold(bold)
    return font


def describe() -> str:
    """一行摘要，供「关于」对话框显示。"""
    from ..core import paths
    from . import i18n

    return i18n.tr_format(
        "{name}（{license}） · 等宽 {mono} · 字号 {scale} · 字体目录 {path}",
        name=i18n.tr_text(_ui_choice.name),
        license=_ui_choice.license,
        mono=i18n.tr_text(_mono_choice.name),
        scale=f"{_scale:.0%}",
        path=paths.asset_path("fonts") or "-",
    )
