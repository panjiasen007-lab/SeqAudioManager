"""界面密度缩放：把**纵向**像素常量按一个系数等比压缩。

为什么需要这个模块
------------------
1080P 显示器（可用高 1040）上，主窗口默认高度占可用区域的 96%，用户观感是
"一打开就近乎全屏"。但**单纯压低窗口高度会直接毁掉曲库行数**：offscreen
实测，窗高 1000 时表格可视 352 px、10 行；把窗高压到 880 只剩 259 px、7 行。

而现有的"字号"设置对布局完全无效 —— 纵向尺寸是代码里硬编码的
（表格行高 34、品牌栏 56、播放条 56），``theme`` 的收尾正则只缩放
``font-size``。实测字号 0.9 / 1.0 / 1.1 三档，行高恒为 34 px、播放条恒为
56 px、可见行数完全一致。

所以正确的杠杆是：**只压缩几何、不动字号**。窗口矮 120 px 的同时各固定
区块也矮 12%，表格就能保住 10 行，而文字仍是 12 px 没有变小。

为什么是 0.88 而不是更小
------------------------
offscreen 窗高 880 下系数扫描（运行期压缩几何、数 ``visibleRegion`` 里的行）：

* ``0.92`` → 9 行
* ``0.90`` → 9 行
* ``0.88`` → **10 行**
* ``0.86`` → 10 行

``0.88`` 是「能达标 10 行」的**最小**压缩量。``0.86`` 虽然也够，但更紧、留白
更拮据 —— 取达标最小值，不为好看多压一档。

为什么默认值是 1.0
------------------
``_scale`` 默认 **1.0**：offscreen 自动化环境不会调 ``set_scale``，因此所有
既有像素断言（播放条 56、行高 34、各种 ``height()`` 等值比较）继续成立。
只有真正起窗口的入口（``app.main``）才按主屏可用高调一次 ``set_scale``。

本模块**刻意不 import** ``theme`` / ``fonts``：``theme`` 反过来要 import 本模块
去缩放 QSS，反向依赖会成环。这里只做纯算术，不认识任何控件。
"""

from __future__ import annotations

import math

#: 当前缩放系数。默认 **1.0**（不缩放）。
#:
#: 这个默认值是有语义的：测试环境不设密度 → 全部几何与今天完全一致。
_scale: float = 1.0

#: 允许的最小 / 最大系数。上限固定 1.0：本模块只负责「把界面压紧」，
#: 放大方向没有需求（用户要放大字号请用字体倍率，那是另一条路径）。
MIN_SCALE = 0.80
MAX_SCALE = 1.0


def set_scale(value: float) -> None:
    """设置全局密度系数（钳到 ``[0.80, 1.0]``）。

    ``None`` / 字符串 / ``NaN`` 这类非法输入一律回落到 ``1.0`` 而不是抛异常：
    这个函数在启动路径上被调用，那里宁可"密度没生效"也不能让程序起不来。

    Args:
        value: 目标系数。正常取值范围 ``0.80 ~ 1.0``。
    """
    global _scale
    _scale = _sanitize(value)


def current() -> float:
    """返回当前密度系数（默认 ``1.0``）。"""
    return _scale


def px(base: int) -> int:
    """把设计稿上的纵向基准像素按当前系数换算成实际像素。

    ``round`` 而非 ``int``：``int`` 是截断，0.88 下所有尺寸都系统性偏小一点点，
    累积起来整列控件会显得比预期紧。``max(1, ...)`` 是硬下限 —— 0 高度的控件
    在 Qt 里等于"不占位"，边框、分隔线会整条消失。

    Args:
        base: 设计基准值（**保持代码里原来的数字**，不要预先乘过系数）。

    Returns:
        缩放后的像素值，最小 1。
    """
    return max(1, round(int(base) * _scale))


def reset() -> None:
    """把系数置回 ``1.0``（用例之间清理全局状态用）。"""
    global _scale
    _scale = 1.0


def policy(available_height: int, platform_name: str) -> float:
    """按屏幕可用高决定启动时该用哪个密度。

    分档依据（``available_height`` 是**可用**高，已扣掉任务栏）：

    * ``offscreen``：固定 ``1.0`` —— 自动化环境的像素断言全部按现状写死，
      不能因为"虚拟屏幕多大"而变；
    * ``>= 1200``（1440p / 4K）：``1.0`` —— 纵向空间本来就富裕，压缩只会让
      24 寸以上的屏幕上文字周围过度拥挤；
    * 其余（1080P 的 1040 档、768p 的 728 档）：``0.88`` —— 这两档才是"窗口
      一打开就顶满屏幕、行数又不够"的现场，也是 0.88 实测达标的区间。

    Args:
        available_height: 主屏可用高度（px）。
        platform_name: ``QApplication.platformName()`` 的返回值。

    Returns:
        密度系数（``1.0`` 或 ``0.88``）。
    """
    if str(platform_name or "").strip().lower() == "offscreen":
        return MAX_SCALE
    try:
        height = int(available_height)
    except (TypeError, ValueError):
        # 量不到屏幕就不要擅自压缩：宁可维持现状，也不要在一个未知环境里
        # 把界面压扁后再让用户去排查。
        return MAX_SCALE
    if height >= 1200:
        return MAX_SCALE
    return 0.88


def _sanitize(value: float) -> float:
    """把任意输入变成合法系数（非法 → ``1.0``，越界 → 钳到边界）。

    Args:
        value: 候选系数，可能是 ``None`` / 字符串 / ``NaN`` / 无穷。

    Returns:
        落在 ``[MIN_SCALE, MAX_SCALE]`` 内的浮点系数。
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return MAX_SCALE
    if math.isnan(number) or math.isinf(number):
        return MAX_SCALE
    if number <= MIN_SCALE:
        return MIN_SCALE
    if number >= MAX_SCALE:
        return MAX_SCALE
    return number
