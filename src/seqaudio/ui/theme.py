"""视觉主题：可一键切换的调色板系统。

设计原则
--------
1. **所有颜色都从 Palette 取**，QSS 由 ``build_qss()`` 按当前调色板现算 ——
   切换主题就是换一套调色板 + 重刷样式表 + 重绘，不再有"改一个颜色要动十几处"的问题。
2. **星空是深色主题的一部分**：深色主题叠在星场之上（面板半透明）；浅色主题
   （黑白极简）背景改为纯色，星场自动关闭。
3. 强调色只用于主按钮与选中态；状态色只出现在胶囊与数字上。

主题清单
--------
深空（默认，蓝）、春（绿）、夏（暖黄）、秋（橙）、冬（冰蓝）、
黑白极简（浅色）、太极（黑白高对比深色）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import density

# ---------------------------------------------------------------- 调色板


@dataclass(frozen=True)
class Palette:
    name: str
    light: bool
    base: str                 # 窗口底
    panel: str                # 面板（半透明）
    card: str                 # 卡片
    input: str                # 输入框
    hover: str                # 悬浮
    active: str               # 按下
    table: str                # 表格
    log: str                  # 日志
    line: str                 # 主分隔线
    line_soft: str            # 次分隔
    fg: str
    fg_dim: str
    fg_mute: str
    accent: str
    accent_hover: str
    accent_dim: str
    cyan: str
    ok: str
    warn: str
    bad: str
    purple: str
    #: 主强调色上的文字色（亮色按钮用深字，深色按钮用白字）
    on_accent: str = "#ffffff"
    #: 背景笔触：stars / vinyl / blossom / sun / leaves / snow / waves /
    #: dusk / taiji / paper / grid
    pattern: str = "stars"


def _rgba(hex_color: str, alpha: float) -> str:
    """``#rrggbb`` → ``rgba(r,g,b,a)``，alpha 取 0~1。"""
    value = hex_color.lstrip("#")
    r, g, b = int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)
    return f"rgba({r},{g},{b},{alpha})"


def _solid(color: str) -> str:
    """把 ``rgba(...)`` 还原成不透明 ``#rrggbb``（QSS 渐变需要可混合的实色）。"""
    if color.startswith("rgba("):
        parts = color[5:-1].split(",")
        return "#{:02x}{:02x}{:02x}".format(
            int(float(parts[0])), int(float(parts[1])), int(float(parts[2]))
        )
    return color


def _readable(color: str, *, dark: str = "#111318", light: str = "#ffffff") -> str:
    """按背景色亮度选白字或深字，保证按钮文字对比度 ≥ 4.5。"""
    value = _solid(color).lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) < 6:
        return light
    rgb = [int(value[index * 2 : index * 2 + 2], 16) / 255 for index in range(3)]
    rgb = [
        channel / 12.92
        if channel <= 0.03928
        else ((channel + 0.055) / 1.055) ** 2.4
        for channel in rgb
    ]
    luminance = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
    white_contrast = 1.05 / (luminance + 0.05)
    return light if white_contrast >= 4.5 else dark


def _mix(color_a: str, color_b: str, weight_b: float) -> str:
    """两色混合，``weight_b`` 是 color_b 的占比（0~1）。"""
    va = color_a.lstrip("#")
    vb = color_b.lstrip("#")
    channels = []
    for index in range(3):
        a = int(va[index * 2 : index * 2 + 2], 16)
        b = int(vb[index * 2 : index * 2 + 2], 16)
        channels.append(round(a * (1 - weight_b) + b * weight_b))
    return "#{:02x}{:02x}{:02x}".format(*channels)


def _dark(
    name: str,
    accent: str,
    *,
    base: str,
    tint: str,
    accent_hover: str,
    cyan: str,
    on_accent: str = "#ffffff",
    pattern: str = "stars",
    fg: str = "#e9edf6",
    fg_dim: str = "#8d97aa",
    fg_mute: str = "#5d677b",
    line: str = "#273244",
    line_soft: str = "#1a2231",
    ok: str = "#3ddc97",
    warn: str = "#f6c85f",
    bad: str = "#ff7a8a",
    purple: str = "#b39dff",
) -> Palette:
    """深色主题：背景笔触可见，面板靠玻璃层（glass.py）绘制。

    面板色的 alpha 只用于**需要 QSS 兜底的地方**（对话框、独立弹出的面板，
    它们不在背景层之下，拿不到磨砂底）。主界面里的 card / statCard 由
    ``glass.GlassMixin`` 自己画，QSS 那边是 transparent，这里的 alpha 不生效。
    所以这里的 alpha 保持较高（0.82）以保证弹窗里的可读性，不会让主界面
    的玻璃变浑。
    """
    return Palette(
        name=name, light=False, base=base,
        panel=_rgba(tint, 0.82), card=_rgba(tint, 0.78), input=_rgba(tint, 0.90),
        hover=_rgba(tint, 0.66), active=_rgba(tint, 0.74),
        table=_rgba(_mix(base, "#000000", 0.28), 0.90),
        log=_rgba(_mix(base, "#000000", 0.46), 0.86),
        line=line, line_soft=line_soft,
        fg=fg, fg_dim=fg_dim, fg_mute=fg_mute,
        accent=accent, accent_hover=accent_hover, accent_dim=_rgba(accent, 0.50),
        cyan=cyan, ok=ok, warn=warn, bad=bad, purple=purple,
        on_accent=on_accent, pattern=pattern,
    )


THEMES: dict[str, Palette] = {
    # 玻璃拟态调色准则
    # ----------------
    # 1. **低饱和**：强调色统一降到 HSL 饱和度的 0.78 倍左右。原配色是「星空/
    #    复古」语境下的高饱和荧光色，在磨砂玻璃上会显得脏且廉价；降饱和后
    #    玻璃的乳白感才出得来，整体更接近 HIFI 器材的哑光金属 + 玻璃。
    # 2. **底色克制**：base/tint 保持极暗（明度 3%~12%），让玻璃板与背景拉开
    #    层次——背景越暗，磨砂提亮越明显。
    # 3. **三级文字**：fg / fg_dim / fg_mute 对比度分别 ≥7 / ≥4.5 / ≥3（有
    #    test_ui_flow 逐个主题断言，改色必须同步验证）。
    # 4. **状态色做成点缀**：ok/warn/bad 只出现在胶囊与数字上，不参与大面积着色。
    "深空": _dark(
        "深空", "#7ba9db", base="#070b14", tint="#101a2c",
        accent_hover="#a5c5e9", cyan="#5abdb4", on_accent="#06101e",
        pattern="stars", fg="#eaf0fa", fg_dim="#9aa7bd", fg_mute="#68758c",
        line="#26344a", line_soft="#192334",
        ok="#61bd93", warn="#d6bc7c", bad="#df8a93", purple="#afa6d6",
    ),
    "黑胶": _dark(
        "黑胶", "#cb9f69", base="#0e0b09", tint="#211a16",
        accent_hover="#e5c090", cyan="#c09572", on_accent="#1a0f07",
        pattern="vinyl", fg="#f0e8dc", fg_dim="#a89a88", fg_mute="#756757",
        line="#3a2c20", line_soft="#251c15",
        ok="#9ab478", warn="#cb9f69", bad="#c97a6c", purple="#b39b7e",
    ),
    "春": _dark(
        "春", "#68b994", base="#0a1411", tint="#142620",
        accent_hover="#96d8b5", cyan="#7dc6bb", on_accent="#06150f",
        pattern="blossom", fg="#e6f4ed", fg_dim="#92b0a2", fg_mute="#637d70",
        line="#244336", line_soft="#172b23",
        ok="#68b994", warn="#d8bc8b", bad="#d18a95", purple="#cf9fb4",
    ),
    "夏": _dark(
        "夏", "#e0ac6c", base="#14100a", tint="#272015",
        accent_hover="#edcb95", cyan="#63bdb0", on_accent="#2a1806",
        pattern="sun", fg="#fdf1e0", fg_dim="#b8a68d", fg_mute="#86735c",
        line="#493821", line_soft="#322719",
        ok="#8ebc96", warn="#e0ac6c", bad="#d98a75", purple="#d9a184",
    ),
    "秋": _dark(
        "秋", "#c67e55", base="#120e0a", tint="#251c14",
        accent_hover="#e09f75", cyan="#c0a97d", on_accent="#1b0d06",
        pattern="leaves", fg="#f4e9de", fg_dim="#ad9784", fg_mute="#796556",
        line="#443222", line_soft="#2d211a",
        ok="#94b177", warn="#c6a05c", bad="#c67d70", purple="#b7947c",
    ),
    "冬": _dark(
        "冬", "#91c4e1", base="#080e16", tint="#101d2d",
        accent_hover="#baddee", cyan="#c0dbe5", on_accent="#061421",
        pattern="snow", fg="#e9f4fc", fg_dim="#94adbf", fg_mute="#61788a",
        line="#264156", line_soft="#182b3b",
        ok="#84c0b0", warn="#d4bd8b", bad="#d595a0", purple="#aba9cc",
    ),
    "海岸": _dark(
        "海岸", "#4bb5a9", base="#071316", tint="#10262a",
        accent_hover="#76d1c7", cyan="#debfa0", on_accent="#042023",
        pattern="waves", fg="#e4f8f4", fg_dim="#8cb4b0", fg_mute="#5c807c",
        line="#1f4648", line_soft="#122f31",
        ok="#4bb5a9", warn="#cfb27d", bad="#d18b8b", purple="#8dbcd4",
    ),
    "暮光": _dark(
        "暮光", "#b893dd", base="#0d0a14", tint="#1e1730",
        accent_hover="#d2b1eb", cyan="#d6a8c8", on_accent="#160a2a",
        pattern="dusk", fg="#f0e9fb", fg_dim="#a598b8", fg_mute="#746686",
        line="#3a2c4f", line_soft="#271e38",
        ok="#8ebcac", warn="#d4bb8b", bad="#d78fa3", purple="#b893dd",
    ),
    "太极": _dark(
        "太极", "#ededed", base="#0a0a0a", tint="#181818",
        accent_hover="#ffffff", cyan="#b8b8b8", on_accent="#0a0a0a",
        pattern="taiji", fg="#f2f2f2", fg_dim="#a6a6a6", fg_mute="#6e6e6e",
        line="#3a3a3a", line_soft="#242424",
        ok="#a2c7a2", warn="#cfbc8a", bad="#cf9494", purple="#b0aac0",
    ),
    "纸白": Palette(
        name="纸白", light=True, base="#ece5d8",
        panel="#f6f0e4", card="#fdf9f0", input="#fbf8f0",
        hover="#e9dfcf", active="#e0d4c2", table="#f9f4e9", log="#f3ecdd",
        line="#c9b9a2", line_soft="#ddd2c0",
        fg="#2b241a", fg_dim="#655a4c", fg_mute="#7a6f62",
        accent="#96602f", accent_hover="#7c4820", accent_dim="#e2c7ab",
        cyan="#3f7d78", ok="#3f7d4b", warn="#a86a1f", bad="#b03a2e", purple="#7b4fa3",
        on_accent="#fff8ee", pattern="paper",
    ),
    "黑白极简": Palette(
        name="黑白极简", light=True, base="#eef0f3",
        panel="#fafbfc", card="#fbfcfd", input="#fbfcfd",
        hover="#e7e9ee", active="#dde0e6", table="#fafbfc", log="#f5f7f9",
        line="#ccd1da", line_soft="#e0e4ea",
        fg="#111318", fg_dim="#4c515b", fg_mute="#6e737d",
        accent="#111318", accent_hover="#343945", accent_dim="#c9ccd4",
        cyan="#167d8d", ok="#16784a", warn="#a35f00", bad="#b3261e", purple="#6b4fa0",
        on_accent="#ffffff", pattern="grid",
    ),
}

CURRENT = "深空"

# ---------------------------------------------------------------- 字体（不随主题变，由 ui/fonts 动态提供）

# ---------------------------------------------------------------- QSS 生成


def _status_colors(p: Palette) -> dict[str, tuple[str, str]]:
    """状态文本 → ``(前景色, 背景色)`` 的映射表。

    背景色用 ``_rgba(同色, 0.14)`` 生成而不是手写色值：状态胶囊的底色
    必须与文字同源同色相，只调透明度；手写两套色值在换主题时必然漂移。

    键是状态的中文原文：状态文本在 core 层就是中文（视为稳定契约），
    这里直接当键用，省掉一层枚举映射。
    """
    return {
        "完成": (p.ok, _rgba(p.ok, 0.14)),
        "失败": (p.bad, _rgba(p.bad, 0.14)),
        "待人工确认": (p.warn, _rgba(p.warn, 0.14)),
        "不支持": (p.fg_mute, _rgba(p.fg_mute, 0.16)),
        "已跳过": (p.fg_mute, _rgba(p.fg_mute, 0.16)),
        "已匹配": (p.accent, _rgba(p.accent, 0.16)),
        "处理中": (p.purple, _rgba(p.purple, 0.16)),
        "读取中": (p.purple, _rgba(p.purple, 0.16)),
        "写入中": (p.purple, _rgba(p.purple, 0.16)),
        "待处理": (p.fg_dim, _rgba(p.fg_dim, 0.12)),
    }


def _scaled_px(value: str) -> str:
    """把单个 ``Npx`` 的数值按当前密度换算，``0`` 原样保留。

    ``0`` 必须留下：它是"这条边不存在"的语义（``QScrollBar`` 的
    ``add-line`` / ``sub-line`` 就是 ``height: 0``），而 ``density.px`` 的
    下限是 1 —— 换成 1px 会凭空冒出两条小箭头。

    Args:
        value: 纯数字字符串（不含 ``px``）。

    Returns:
        带 ``px`` 单位的目标字符串。
    """
    number = int(value)
    if number == 0:
        return "0px"
    return f"{density.px(number)}px"


def _scaled_all_px(text: str) -> str:
    """把一段值里出现的所有 ``Npx`` 都按密度缩（``0px`` 保持）。

    Args:
        text: QSS 属性值片段，如 ``"12px"`` 或 ``"8px 8px"``。

    Returns:
        缩放后的同结构片段。
    """
    return re.sub(r"(\d+)px", lambda m: _scaled_px(m.group(1)), text)


def _sub_vertical_single(match: re.Match) -> str:
    """``padding-top: 7px`` / ``min-height: 21px`` 这类单值属性：整体缩。

    Args:
        match: 命中 ``属性名: Npx`` 的正则结果。

    Returns:
        重建后的整条声明（含 ``px`` 单位与分号）。
    """
    return f"{match.group(1)}: {_scaled_px(match.group(2))};"


def _sub_all_px(match: re.Match) -> str:
    """``border-radius: 12px`` / ``spacing: 8px``：值里所有 px 一起缩。

    Args:
        match: 命中 ``属性名: 值;`` 的正则结果。

    Returns:
        重建后的整条声明。
    """
    return f"{match.group(1)}: {_scaled_all_px(match.group(2))};"


def _sub_vertical_shorthand(match: re.Match) -> str:
    """``padding: 7px 24px 7px 14px`` 这类简写：**只缩纵向分量**。

    横向一律不动。用户投诉的是"窗口太高"，而按钮左右 padding 一缩，
    ``ElidedPushButton`` 按 ``_hpad()`` 算出的可用宽度就对不上实际绘制宽度，
    长文案会硬裁而不是打省略号。纵向按 CSS 简写的展开规则取：
    1 个值 = 四边；2 个值 = 上下 / 左右；3~4 个值 = 第 1、3 个是上下。

    Args:
        match: 命中 ``padding|margin: 值;`` 的正则结果。

    Returns:
        重建后的整条声明（横向分量原样保留）。
    """
    prop = match.group(1)
    parts = match.group(2).strip().split()
    if len(parts) == 1:
        vertical = {0}
    elif len(parts) == 2:
        vertical = {0}
    else:
        vertical = {0, 2}
    rebuilt = []
    for index, token in enumerate(parts):
        number = re.fullmatch(r"(-?\d+)px", token)
        if number is None or index not in vertical:
            rebuilt.append(token)
            continue
        value = int(number.group(1))
        if value <= 0:
            # 负 margin 是刻意的叠压（如滑块 handle 的 -5px），0 是"没有这条边"
            rebuilt.append(token)
            continue
        rebuilt.append(f"{density.px(value)}px")
    return f"{prop}: {' '.join(rebuilt)};"


#: ``width`` / ``height`` 的独立声明（前面不能是字母或 ``-``，否则会误吃
#: ``min-width`` / ``max-height`` 这类另一套语义的属性）。
_WIDTH_DECL = re.compile(r"(?<![\w-])width\s*:\s*(\d+)px")
_HEIGHT_DECL = re.compile(r"(?<![\w-])height\s*:\s*(\d+)px")
#: 一条 QSS 声明块（``选择器 { 声明 }`` 里花括号内的部分）。
_DECL_BLOCK = re.compile(r"\{([^{}]*)\}")


def _square_pairs(block: str) -> set[int]:
    """找出块内「宽高写成同一个数」的值（这些是正方形，宽高必须同步缩）。

    ``QCheckBox::indicator { width: 15px; height: 15px; }`` 如果把高缩成 13 而
    宽留在 15，复选框会变成一个扁横条 —— 这是缩放纵向尺寸时最容易踩的坑。
    判据很直白：同一块里 width 与 height 出现了相同的数值。

    Args:
        block: 单条声明块的正文。

    Returns:
        需要在 ``width`` 上也做缩放的原始像素值集合。
    """
    widths = {int(v) for v in _WIDTH_DECL.findall(block)}
    heights = {int(v) for v in _HEIGHT_DECL.findall(block)}
    return widths & heights


def _scale_block(block: str) -> str:
    """按密度压缩**一条**声明块里的纵向像素（横向只在正方形时同步）。

    按块处理而不是全文替换，是因为"要不要缩 width"取决于块内宽高是否相等 ——
    这个信息在逐条正则里看不到。

    Args:
        block: 花括号内的声明正文（不含 ``{`` / ``}``）。

    Returns:
        压缩后的声明正文。
    """
    squares = _square_pairs(block)
    if squares:
        block = _WIDTH_DECL.sub(
            lambda m: (
                f"width: {_scaled_px(m.group(1))}"
                if int(m.group(1)) in squares
                else m.group(0)
            ),
            block,
        )
    block = re.sub(
        r"(?<![\w-])(min-height|height)\s*:\s*(\d+)px\s*;",
        _sub_vertical_single,
        block,
    )
    block = re.sub(
        r"(?<![\w-])(border-radius|spacing)\s*:\s*([^;]+);",
        _sub_all_px,
        block,
    )
    block = re.sub(
        r"(?<![\w-])(padding(?:-top|-bottom)?|margin(?:-top|-bottom)?)\s*:\s*([^;]+);",
        _sub_vertical_shorthand,
        block,
    )
    return block


def _scale_density(qss: str) -> str:
    """按当前界面密度压缩 QSS 里的**纵向**像素值。

    为什么要有这一步
    ----------------
    纵向尺寸大半是硬编码的（行高 34、品牌栏 56、播放条 56），光改字号动不了
    布局 —— 实测字号 0.9 / 1.0 / 1.1 三档，行高恒为 34 px、行数完全一致。
    QSS 里的 padding / min-height 也是同一批"看不见的纵向预算"，一起缩才能
    让 880 高的窗口保住曲库 10 行。系数 >= 1.0 时直接返回原文（零改动）。

    刻意不动的三样
    --------------
    * ``font-size`` —— 归字体倍率（``fonts.scale_px``）管。两套倍率相乘会让
      12 px 在 0.88 下掉到 10 px，用户会以为"整个界面被缩小了"，而实际诉求
      只是窗口别顶满屏幕；
    * ``width`` / ``min-width`` —— 横向 1420 是合理值（占 1920 的 74%），
      用户投诉的只有高度。**唯一例外**：同一块内宽高写成同一个数的正方形控件
      （复选框 / 单选点 / 滑块 handle），宽必须跟着高一起缩，否则会被压扁；
    * ``border: 1px`` 的描边粗细 —— 缩成 0 会整条边框消失。

    ``height`` 与代码里的 ``setFixedHeight`` 会重叠，两者共存无害：代码钉死的
    控件以代码为准，QSS 管没被钉死的那部分。

    Args:
        qss: ``build_qss`` 生成（且已处理过字号）的整份样式表。

    Returns:
        压缩后的样式表；密度为 1.0 时原样返回。
    """
    if density.current() >= 1.0:
        return qss
    return _DECL_BLOCK.sub(lambda m: "{" + _scale_block(m.group(1)) + "}", qss)


def build_qss(p: Palette) -> str:
    """按调色板生成整份 QSS 文本。

    字体从 ``fonts.ui_css()`` / ``fonts.mono_css()`` 取而不是写死字体名：
    字体是可配置的（界面字体/数据字体），写死会让设置面板里的字体选项失效。

    整份 QSS 一次性生成并 ``setStyleSheet`` 应用：Qt 对每条规则都要重新
    匹配选择器，逐控件设样式在几百个控件时会有明显的启动延迟。
    """
    from . import fonts

    ui_font = fonts.ui_css()
    mono_font = fonts.mono_css()
    qss = f"""
/* ============================== 基础 ============================== */
QWidget {{
    background: transparent;
    color: {p.fg};
    font-family: {ui_font};
    font-size: 12px;
}}
QMainWindow {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 {_mix(p.base, p.accent, 0.10)},
        stop:0.42 {p.base},
        stop:1 {_mix(p.base, p.accent, 0.04)});
}}
QDialog {{ background: {p.base}; }}

QToolTip {{
    background: {p.panel};
    color: {p.fg};
    border: 1px solid {p.line};
    border-radius: 6px;
    padding: 6px 8px;
}}

/* ============================== 工具栏 ============================== */
QToolBar {{ background: transparent; border: none; padding: 0; spacing: 6px; }}
QToolBar::separator {{ background: {p.line}; width: 1px; margin: 8px 10px; }}

QToolButton {{
    background: transparent; border: 1px solid transparent; border-radius: 10px;
    padding: 7px 13px; color: {p.fg_dim}; font-size: 12px;
}}
QToolButton:hover {{ background: {_rgba(p.accent, 0.10)}; border-color: {_rgba(p.accent, 0.55)}; color: {p.fg}; }}
QToolButton:pressed {{ background: {_rgba(p.accent, 0.16)}; }}
QToolButton:disabled {{ color: {p.fg_mute}; background: transparent; border-color: transparent; }}
QToolButton#accent {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 {p.accent}, stop:1 {_mix(p.accent, p.cyan, 0.35)});
    border: 1px solid {_rgba(p.accent_hover, 0.85)};
    color: {p.on_accent}; font-weight: 600;
}}
QToolButton#accent:hover {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 {p.accent_hover}, stop:1 {_mix(p.accent_hover, p.cyan, 0.35)});
    border-color: {p.accent_hover};
}}
QToolButton#accent:disabled {{
    background: {p.accent_dim}; border-color: {p.accent_dim};
    color: {_mix(p.on_accent, p.base, 0.55)};
}}

/* ============================== 按钮 ============================== */
QPushButton {{
    background: {_rgba(p.fg, 0.035)};
    border: 1px solid {_rgba(p.line, 0.90)};
    border-radius: 10px;
    padding: 7px 15px; color: {p.fg};
}}
QPushButton:hover {{
    background: {_rgba(p.accent, 0.10)};
    border-color: {_rgba(p.accent, 0.55)};
}}
QPushButton:pressed {{ background: {_rgba(p.accent, 0.16)}; }}
QPushButton:disabled {{
    color: {p.fg_mute}; background: transparent;
    border-color: {_rgba(p.line_soft, 0.90)};
}}
/* 主按钮：渐变底 + 亮色微光描边 —— 「边框加点微光」的落点 */
QPushButton#primary {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 {p.accent}, stop:0.55 {_mix(p.accent, p.accent_hover, 0.35)},
        stop:1 {_mix(p.accent, p.cyan, 0.28)});
    border: 1px solid {_rgba(p.accent_hover, 0.92)};
    color: {p.on_accent}; font-weight: 600; padding: 7px 18px;
}}
QPushButton#primary:hover {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 {p.accent_hover}, stop:0.55 {_mix(p.accent_hover, p.cyan, 0.22)},
        stop:1 {_mix(p.accent_hover, p.cyan, 0.40)});
    border-color: {p.accent_hover};
}}
QPushButton#primary:pressed {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 {_mix(p.accent, p.base, 0.18)}, stop:1 {_mix(p.accent, p.cyan, 0.20)});
}}
QPushButton#primary:disabled {{
    background: {p.accent_dim}; border-color: {p.accent_dim};
    color: {_mix(p.on_accent, p.base, 0.55)};
}}
QPushButton#ghost {{
    background: transparent; border: 1px solid {_rgba(p.line, 0.85)}; color: {p.fg_dim};
}}
QPushButton#ghost:hover {{
    background: {_rgba(p.accent, 0.10)}; border-color: {_rgba(p.accent, 0.60)};
    color: {p.fg};
}}
QPushButton#danger {{ color: {p.bad}; border-color: {_rgba(p.bad, 0.45)}; }}
QPushButton#danger:hover {{ border-color: {p.bad}; background: {_rgba(p.bad, 0.12)}; }}
QPushButton#dangerSolid {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 {_rgba(p.bad, 0.92)}, stop:1 {_rgba(_mix(p.bad, p.cyan, 0.25), 0.92)});
    border: 1px solid {_rgba(p.bad, 0.72)};
    color: {_readable(p.bad)}; font-weight: 600;
}}
QPushButton#dangerSolid:hover {{ background: {p.bad}; }}
QPushButton#dangerSolid:disabled {{
    background: {_rgba(p.bad, 0.35)}; border-color: {_rgba(p.bad, 0.2)};
    color: {p.fg_mute};
}}
QPushButton#success {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 {_rgba(p.ok, 0.94)}, stop:1 {_rgba(_mix(p.ok, p.cyan, 0.28), 0.94)});
    border: 1px solid {_rgba(p.ok, 0.80)};
    color: {_readable(p.ok)}; font-weight: 600;
}}
QPushButton#success:hover {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 {p.ok}, stop:1 {_mix(p.ok, p.cyan, 0.22)});
    border-color: {_mix(p.ok, p.cyan, 0.30)};
}}
QPushButton#success:disabled {{
    background: {_rgba(p.ok, 0.35)}; border-color: {_rgba(p.ok, 0.2)};
    color: {p.fg_mute};
}}
QPushButton#chip {{
    background: transparent; border: 1px solid {_rgba(p.line, 0.90)};
    border-radius: 16px; padding: 3px 12px; color: {p.fg_dim}; font-size: 11px;
}}
QPushButton#chip:hover {{ border-color: {_rgba(p.accent, 0.60)}; color: {p.fg}; }}
QPushButton#chip:checked {{
    background: {_rgba(p.accent, 0.16)}; border-color: {p.accent};
    color: {p.fg}; font-weight: 600;
}}

/* ============================== 容器 ============================== */
/* 玻璃拟态：card / statCard / panelBox 的**背景**不再由 QSS 画。
   它们继承 ``glass.GlassMixin``，在 paintEvent 里读背景像素 → 糊掉 → 当底板
   （磨砂 + 边缘高光 + 柔和投影）。QSS 这里必须留 transparent，否则会先铺一层
   不透明底把玻璃层盖死 —— 这是整个改造里最容易踩的一脚。
   边框仍由 QSS 给（1px 极淡 accent），作为玻璃的「靠缝」外描边。 */
QFrame#card {{
    background: transparent;
    border: 1px solid {_rgba(p.accent, 0.16)}; border-radius: 14px;
}}
QFrame#card:hover {{ border-color: {_rgba(p.accent, 0.42)}; }}
QFrame#statCard {{
    background: transparent;
    border: 1px solid {_rgba(p.accent, 0.16)}; border-radius: 12px;
}}
QFrame#statCard:hover {{
    background: transparent;
    border-color: {_rgba(p.accent, 0.52)};
}}
QFrame#brandBar {{
    background: {_rgba(p.base, 0.55)};
    border: none; border-bottom: 1px solid {_rgba(p.accent, 0.28)};
}}
QFrame#panelBox {{
    background: {p.panel}; border: 1px solid {_rgba(p.accent, 0.16)}; border-radius: 14px;
}}
QFrame#hLine {{ background: {p.line_soft}; border: none; }}
QFrame#vLine {{ background: {p.line_soft}; border: none; }}

/* 八列功能区：极淡圆角底座 + 更淡的小标题。
   底座几乎不可见（透明度 0.02）—— 它的作用是「分组」而非「装饰」，
   一旦画出明显边框，八块底板会抢走按钮的注意力，反而更乱。 */
QFrame#actionColumn {{
    background: {_rgba(p.fg, 0.020)};
    border: 1px solid {_rgba(p.line_soft, 0.55)};
    border-radius: 10px;
}}
QLabel#actionColTitle {{
    color: {p.fg_mute}; font-size: 10px; font-weight: 600;
    letter-spacing: 0.4px; padding: 0 2px 0 2px;
}}
/* 列内按钮收紧 padding：纵向 7px→2px，横向 15px→8px。
   纵向：每列 2 个按钮 × 10 px 富余 = 20 px，放在一列里就是白丢表格行。
   横向：八列并列，每列 2 个按钮、每个省 14 px ≈ 112 px，
   正好把俄语界面从 1144 px 压回 1012 px 的可用宽度内。 */
QFrame#actionColumn QPushButton {{
    padding: 2px 8px; min-height: 21px; border-radius: 8px;
}}

/* 均衡器频段小卡：圆角 8 px + 极淡底，hover 时 accent 提亮 */
QFrame#eqBandCell {{
    background: {_rgba(p.fg, 0.03)};
    border: 1px solid {_rgba(p.line_soft, 0.60)};
    border-radius: 8px;
}}
QFrame#eqBandCell:hover {{
    background: {_rgba(p.accent, 0.10)};
    border-color: {_rgba(p.accent, 0.35)};
}}
QFrame#eqBandCell[eqActive="false"] {{ background: transparent; border-color: {p.line_soft}; }}

QLabel#brandTitle {{ color: {p.fg}; font-size: 16px; font-weight: 700; }}
QLabel#brandSub {{ color: {p.fg_mute}; font-size: 10px; }}
QLabel#statLabel {{ color: {p.fg_mute}; font-size: 11px; }}
QLabel#statValue {{ font-family: {mono_font}; font-size: 21px; font-weight: 700; }}
QLabel#sectionTitle {{ color: {p.fg}; font-size: 12px; font-weight: 700; }}
QLabel#hint {{ color: {p.fg_mute}; font-size: 11px; }}
QLabel#strong {{ color: {p.fg}; font-weight: 600; }}
QLabel#warnHint {{ color: {p.warn}; font-size: 11px; }}
QLabel#mono {{ font-family: {mono_font}; color: {p.fg_dim}; }}
QPushButton#smallGhost {{
    background: {_rgba(p.fg, 0.03)};
    border: 1px solid {_rgba(p.line, 0.80)};
    border-radius: 8px; color: {p.fg_mute}; padding: 1px 10px; font-size: 11px;
}}
QPushButton#smallGhost:hover {{
    color: {p.fg}; border-color: {_rgba(p.accent, 0.55)};
    background: {_rgba(p.accent, 0.10)};
}}

/* ============================== 表格 ============================== */
/* 表格是界面里面积最大的一块，玻璃质感全靠 QSS 做（不能塞进 paintEvent：
   QTableView 的内容画在 viewport 上，自己画底会被 viewport 盖掉）。
   手法：极低不透明度的实色底 + 一圈更亮的描边 + 交替行用更透的色，
   让下面的背景笔触仍能若隐若现，形成「雾面玻璃」而不是「实心色块」。 */
QTableView, QTableWidget {{
    background: {_rgba(_solid(p.table), 0.62)};
    alternate-background-color: {_rgba(_solid(p.table), 0.34)};
    border: 1px solid {_rgba(p.fg, 0.10)}; border-radius: 12px;
    selection-background-color: {_mix(_solid(p.table), p.accent, 0.30)}; selection-color: {p.fg};
    outline: none; gridline-color: transparent;
}}
QTableView::item {{ padding: 2px 8px; border: none; }}
QTableView::item:selected {{ background: {_mix(_solid(p.table), p.accent, 0.30)}; color: {p.fg}; }}
QTableView::item:hover {{ background: {_mix(_solid(p.table), p.accent, 0.10)}; }}
QTableView::item:selected:hover {{ background: {_mix(_solid(p.table), p.accent, 0.38)}; }}

QHeaderView {{ background: transparent; }}
QHeaderView::section {{
    background: {_rgba(_solid(p.table), 0.50)}; color: {p.fg_dim}; border: none;
    border-bottom: 1px solid {_rgba(p.accent, 0.22)};
    padding: 9px 8px; font-size: 11px; font-weight: 600;
}}
QHeaderView::section:hover {{ color: {p.fg}; background: {_rgba(p.accent, 0.10)}; }}
QTableCornerButton::section {{ background: {_rgba(_solid(p.table), 0.50)}; border: none; }}

/* ============================== 输入 ============================== */
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit {{
    background: {p.input}; border: 1px solid {_rgba(p.line, 0.90)}; border-radius: 10px;
    padding: 6px 9px; color: {p.fg};
    selection-background-color: {p.accent_dim}; selection-color: {p.fg};
}}
QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
    border-color: {_rgba(p.accent, 0.45)};
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus {{
    /* 用不透明的混合色而不是 rgba()：半透明底在没有绘制背景的父控件上会叠到
       系统默认白底，导致「白底白字」（输入框失焦后看不出，聚焦时整块变白）。
       边框用 accent 提亮到 accent_hover 模拟发光，背景只掺 10% accent 内发光。 */
    border: 1px solid {_mix(p.accent, p.accent_hover, 0.35)};
    background: {_mix(_solid(p.input), p.accent, 0.10)};
}}
QLineEdit::placeholder {{ color: {p.fg_mute}; }}
QLineEdit#searchInput {{
    background: {p.input}; border: 1px solid {_rgba(p.line, 0.90)}; border-radius: 10px;
    padding-left: 30px; padding-right: 8px; color: {p.fg};
}}
QLineEdit#searchInput:focus {{
    border: 1px solid {_mix(p.accent, p.accent_hover, 0.35)};
    background: {_mix(_solid(p.input), p.accent, 0.10)};
}}
/* 下拉标记：QSS 只能用矩形/椭圆（「透明左右边框 + 实心上边框」的三角技巧在
   Windows 样式下会画成方块），这里用一个 6 px 圆点作为弹出指示，与整体圆角
   语言一致；不写规则则退化成深色系统箭头（深色主题下不可见）。 */
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox::down-arrow {{
    image: none; background: {p.fg_mute}; border-radius: 3px;
    width: 6px; height: 6px; margin-right: 7px;
}}
QComboBox QAbstractItemView {{
    background: {p.panel}; border: 1px solid {_rgba(p.accent, 0.25)}; border-radius: 12px;
    padding: 4px; selection-background-color: {_rgba(p.accent, 0.16)}; outline: none;
}}
QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {{ background: transparent; border: none; width: 16px; }}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    image: none; width: 0; height: 0;
    border-left: 3px solid transparent; border-right: 3px solid transparent;
    border-bottom: 4px solid {p.fg_mute};
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    image: none; width: 0; height: 0;
    border-left: 3px solid transparent; border-right: 3px solid transparent;
    border-top: 4px solid {p.fg_mute};
}}

QTextBrowser {{
    background: {p.card}; border: 1px solid {_rgba(p.line_soft, 0.90)}; border-radius: 12px;
    padding: 6px; color: {p.fg_dim};
}}
QTextBrowser#licenseView {{ font-family: {mono_font}; font-size: 11px; }}

/* ============================== 勾选 / 单选 ============================== */
QCheckBox {{ spacing: 8px; color: {p.fg_dim}; background: transparent; }}
QCheckBox:hover {{ color: {p.fg}; }}
QCheckBox::indicator {{
    width: 15px; height: 15px; border: 1px solid {_rgba(p.line, 0.90)};
    border-radius: 5px; background: {p.input};
}}
QCheckBox::indicator:hover {{ border-color: {p.accent}; }}
QCheckBox::indicator:checked {{ background: {p.accent}; border-color: {p.accent_hover}; image: none; }}

QRadioButton {{ spacing: 9px; color: {p.fg_dim}; background: transparent; padding: 3px 0; }}
QRadioButton:hover {{ color: {p.fg}; }}
QRadioButton::indicator {{
    width: 15px; height: 15px; border: 1px solid {_rgba(p.line, 0.90)};
    border-radius: 8px; background: {p.input};
}}
QRadioButton::indicator:hover {{ border-color: {p.accent}; }}
QRadioButton::indicator:checked {{ border: 1px solid {p.accent_hover}; background: {p.accent}; }}

/* ============================== 分组 ============================== */
QGroupBox {{
    background: {p.panel}; border: 1px solid {_rgba(p.accent, 0.16)}; border-radius: 14px;
    margin-top: 16px; padding: 14px 12px 12px 12px; font-size: 12px; font-weight: 700; color: {p.fg};
}}
QGroupBox::title {{
    subcontrol-origin: margin; subcontrol-position: top left; left: 12px; padding: 0 6px;
    color: {p.fg_dim}; background: transparent;
}}

/* ============================== 进度 ============================== */
QProgressBar {{
    background: {p.card}; border: none; border-radius: 3px;
    height: 5px; text-align: center; color: transparent;
}}
QProgressBar::chunk {{
    border-radius: 3px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {p.accent}, stop:1 {p.cyan});
}}

/* ============================== 滑杆 ============================== */
/* 界面不透明度（品牌条右侧）：3 px 轨道 + 圆角 handle */
QSlider#uiOpacity::groove:horizontal {{
    height: 3px; background: {_rgba(p.fg, 0.14)}; border-radius: 2px;
}}
QSlider#uiOpacity::sub-page:horizontal {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {p.accent}, stop:1 {p.cyan});
    border-radius: 2px;
}}
QSlider#uiOpacity::handle:horizontal {{
    width: 12px; height: 12px; margin: -5px 0; border-radius: 6px;
    background: {p.fg}; border: 1px solid {p.accent};
}}
QSlider#uiOpacity::handle:horizontal:hover {{ background: {p.accent_hover}; border-color: {p.cyan}; }}

/* EQ 频段竖向滑杆：4 px 轨道 + 12×12 圆角 handle。
   轨道上下**同色**（中性 10% 前景）：Qt 的 vertical sub-page 是 handle 上方、
   add-page 是下方，只给一侧上色会读成「电平柱」而不是推子；数值靠 handle 位置、
   顶部 dB 数字与曲线预览三处表达。 */
QSlider#eqBand::groove:vertical {{
    width: 4px; background: {_rgba(p.fg, 0.10)}; border-radius: 2px;
}}
QSlider#eqBand::sub-page:vertical {{
    background: {_rgba(p.fg, 0.10)}; border-radius: 2px;
}}
QSlider#eqBand::add-page:vertical {{
    background: {_rgba(p.fg, 0.10)}; border-radius: 2px;
}}
QSlider#eqBand::handle:vertical {{
    height: 13px; width: 13px; margin: 0 -5px; border-radius: 7px;
    background: {p.fg}; border: 1px solid {p.accent};
}}
QSlider#eqBand::handle:vertical:hover {{ background: {p.accent_hover}; border-color: {p.cyan}; }}
QSlider#eqBand:disabled::handle:vertical {{ background: {p.fg_mute}; border-color: transparent; }}

/* ============================== 状态栏 ============================== */
QStatusBar {{ background: {_rgba(p.base, 0.72)}; border-top: 1px solid {_rgba(p.line_soft, 0.90)}; color: {p.fg_mute}; font-size: 11px; }}
QStatusBar::item {{ border: none; }}

/* ============================== 分割器 ============================== */
QSplitter::handle {{ background: transparent; }}
QSplitter::handle:horizontal {{ width: 10px; }}
QSplitter::handle:hover {{ background: {_rgba(p.accent, 0.18)}; }}

/* ============================== 滚动条 ============================== */
QScrollBar:vertical {{ background: transparent; width: 7px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {_rgba(p.fg, 0.16)}; border-radius: 4px; min-height: 26px; }}
QScrollBar::handle:vertical:hover {{ background: {_rgba(p.accent, 0.55)}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QScrollBar:horizontal {{ background: transparent; height: 7px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {_rgba(p.fg, 0.16)}; border-radius: 4px; min-width: 26px; }}
QScrollBar::handle:horizontal:hover {{ background: {_rgba(p.accent, 0.55)}; }}
QScrollArea#eqScroll {{ background: transparent; border: none; }}

/* ============================== 菜单 ============================== */
QMenu {{
    background: {p.panel}; border: 1px solid {_rgba(p.accent, 0.22)};
    border-radius: 12px; padding: 6px;
}}
QMenu::item {{ padding: 7px 24px 7px 14px; border-radius: 8px; color: {p.fg_dim}; }}
QMenu::item:selected {{ background: {_rgba(p.accent, 0.16)}; color: {p.fg}; }}
QMenu::item:disabled {{ color: {p.fg_mute}; }}
QMenu::separator {{ height: 1px; background: {p.line_soft}; margin: 5px 8px; }}
QMenu::indicator {{ width: 13px; height: 13px; margin-left: 6px; }}

/* ============================== 日志 ============================== */
QPlainTextEdit#logView {{
    background: {p.log}; border: 1px solid {_rgba(p.line_soft, 0.90)}; border-radius: 12px;
    padding: 8px 10px; font-family: {mono_font}; font-size: 11px; color: {p.fg_dim};
}}

/* ============================== Tab ============================== */
QTabWidget::pane {{
    border: 1px solid {_rgba(p.accent, 0.20)}; border-radius: 12px;
    background: {p.panel}; top: -1px;
}}
QTabBar::tab {{
    background: transparent; padding: 8px 18px; border-radius: 9px;
    color: {p.fg_mute}; border: none; margin-right: 4px;
}}
QTabBar::tab:hover {{ color: {p.fg_dim}; background: {_rgba(p.accent, 0.08)}; }}
QTabBar::tab:selected {{
    color: {p.fg};
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 {_rgba(p.accent, 0.22)}, stop:1 {_rgba(p.accent, 0.10)});
    font-weight: 600;
}}
"""
    qss = re.sub(
        r"font-size:\s*(\d+)px",
        lambda m: f"font-size: {fonts.scale_px(int(m.group(1)))}px",
        qss,
    )
    return _scale_density(qss)


# ---------------------------------------------------------------- 运行时应用


def is_light(name: str) -> bool:
    """主题是否为浅色（用于原生标题栏、图标反色等判断）。

    未知主题名返回 ``False``（按深色处理）：程序默认主题是深色，
    拿不到调色板时按深色处理与默认体验一致，不会出现白底白字的瞬间。
    """
    palette = THEMES.get(name)
    return bool(palette and palette.light)


def apply_theme(name: str) -> str:
    """切换主题：更新全局色值并返回新的 QSS。"""
    global CURRENT, BG_BASE, BG_PANEL, BG_CARD, BG_HOVER, BG_ACTIVE
    global LINE, LINE_SOFT, FG, FG_DIM, FG_MUTE
    global ACCENT, ACCENT_HOVER, ACCENT_DIM, CYAN, OK, WARN, BAD, PURPLE
    global SURFACE_PANEL, SURFACE_CARD, SURFACE_INPUT, SURFACE_HOVER, SURFACE_ACTIVE
    global SURFACE_TABLE, SURFACE_LOG, SURFACE_SOLID, STATUS_COLORS, QSS

    palette = THEMES.get(name)
    if palette is None:
        return build_qss(THEMES[CURRENT])

    CURRENT = name
    BG_BASE = palette.base
    BG_PANEL = SURFACE_PANEL = palette.panel
    BG_CARD = SURFACE_CARD = palette.card
    SURFACE_INPUT = palette.input
    BG_HOVER = SURFACE_HOVER = palette.hover
    BG_ACTIVE = SURFACE_ACTIVE = palette.active
    SURFACE_TABLE = palette.table
    SURFACE_LOG = palette.log
    SURFACE_SOLID = palette.panel
    LINE = palette.line
    LINE_SOFT = palette.line_soft
    FG = palette.fg
    FG_DIM = palette.fg_dim
    FG_MUTE = palette.fg_mute
    ACCENT = palette.accent
    ACCENT_HOVER = palette.accent_hover
    ACCENT_DIM = palette.accent_dim
    CYAN = palette.cyan
    OK = palette.ok
    WARN = palette.warn
    BAD = palette.bad
    PURPLE = palette.purple
    STATUS_COLORS = _status_colors(palette)
    QSS = build_qss(palette)
    return QSS


# ---------------------------------------------------------------- 初始状态（默认深空）

_dark = THEMES["深空"]
BG_BASE = _dark.base
BG_PANEL = SURFACE_PANEL = _dark.panel
BG_CARD = SURFACE_CARD = _dark.card
SURFACE_INPUT = _dark.input
BG_HOVER = SURFACE_HOVER = _dark.hover
BG_ACTIVE = SURFACE_ACTIVE = _dark.active
SURFACE_TABLE = _dark.table
SURFACE_LOG = _dark.log
SURFACE_SOLID = _dark.panel
LINE = _dark.line
LINE_SOFT = _dark.line_soft
FG = _dark.fg
FG_DIM = _dark.fg_dim
FG_MUTE = _dark.fg_mute
ACCENT = _dark.accent
ACCENT_HOVER = _dark.accent_hover
ACCENT_DIM = _dark.accent_dim
CYAN = _dark.cyan
OK = _dark.ok
WARN = _dark.warn
BAD = _dark.bad
PURPLE = _dark.purple
STATUS_COLORS = _status_colors(_dark)
QSS = build_qss(_dark)
