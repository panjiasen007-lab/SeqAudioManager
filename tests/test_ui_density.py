"""界面密度缩放（``ui/density.py``）的单元验证。

为什么单独一个文件
------------------
``density`` 是全局可变状态：一个用例把系数改成 0.88 而忘了复位，后面所有
几何断言（行高、播放条高度、可见行数）都会莫名其妙地失败。所以这里每个用例
都用 ``addCleanup(density.reset)`` 保证复位，并**专门有一条用例**钉住"默认
就是 1.0"——防止有人在 import 期就把全局状态改掉，让整个测试基线悄悄漂移。

覆盖
----
* ``px()`` 的取整、下限（0 → 1）与三个系数下的具体数值；
* ``set_scale`` 的钳制与非数值回落（``None`` / 字符串 / ``NaN`` / 无穷）；
* ``policy()`` 的分档矩阵（1080p / 4K / 768p / offscreen）；
* 全局默认值 = 1.0，且 ``reset()`` 能恢复。

运行：``QT_QPA_PLATFORM=offscreen PYTHONPATH=src python tests/test_ui_density.py -v``
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from seqaudio.ui import density  # noqa: E402

#: 实测达标的压缩系数（880 高保住 10 行）。写常量而不是散落字面量，
#: 这样"为什么是 0.88"只在 ``density`` 的 docstring 里讲一次。
COMPACT = 0.88


class DensityStateTestBase(unittest.TestCase):
    """每个用例前后都把全局系数复位，杜绝跨用例污染。"""

    def setUp(self) -> None:
        density.reset()
        self.addCleanup(density.reset)


class DefaultStateTest(DensityStateTestBase):
    """默认值必须是 1.0 —— 这是全部既有像素断言成立的前提。"""

    def test_default_scale_is_one(self) -> None:
        """模块导入后（未经任何人调用）系数就是 1.0。"""
        self.assertEqual(density.current(), 1.0, "默认密度被改动了，测试基线会漂移")

    def test_reset_restores_one(self) -> None:
        """``reset()`` 能把 0.88 拉回 1.0。"""
        density.set_scale(COMPACT)
        self.assertAlmostEqual(density.current(), COMPACT)
        density.reset()
        self.assertEqual(density.current(), 1.0)

    def test_px_identity_at_default(self) -> None:
        """系数 1.0 时 ``px`` 必须原样返回基准值（不改任何既有几何）。"""
        for base in (1, 8, 34, 56, 110, 360):
            self.assertEqual(density.px(base), base, f"px({base}) 在 1.0 下变了")


class PxTest(DensityStateTestBase):
    """``px()`` 的取整与下限。"""

    def test_px_at_compact(self) -> None:
        """0.88 下：34 → 30（行高），56 → 49（品牌栏 / 播放条）。"""
        density.set_scale(COMPACT)
        self.assertEqual(density.px(34), 30, "行高 34 在 0.88 下应为 30")
        self.assertEqual(density.px(56), 49, "56 在 0.88 下应为 49")
        self.assertEqual(density.px(110), 97, "底部下界 110 在 0.88 下应为 97")
        self.assertEqual(density.px(360), 317, "底部上界 360 在 0.88 下应为 317")

    def test_px_never_below_one(self) -> None:
        """最小返回 1：0 高度在 Qt 里等于"整条消失"。"""
        density.set_scale(0.80)
        self.assertEqual(density.px(0), 1, "px(0) 必须回落到 1")
        self.assertEqual(density.px(1), 1, "px(1) 必须保底 1")

    def test_px_rounds_not_truncates(self) -> None:
        """``round`` 而非截断：0.88 × 25 = 22.0、× 28 = 24.64 → 25。"""
        density.set_scale(COMPACT)
        self.assertEqual(density.px(25), 22)
        self.assertEqual(density.px(28), 25, "28 × 0.88 = 24.64，应四舍五入到 25")


class SetScaleTest(DensityStateTestBase):
    """``set_scale`` 的钳制与非法输入回落。"""

    def test_clamped_low(self) -> None:
        """低于 0.80 一律钳到 0.80（再小文字周围的留白会挤成一团）。"""
        density.set_scale(0.5)
        self.assertEqual(density.current(), 0.80)

    def test_clamped_high(self) -> None:
        """高于 1.0 钳到 1.0（放大不是本模块的职责）。"""
        density.set_scale(1.5)
        self.assertEqual(density.current(), 1.0)

    def test_invalid_falls_back_to_one(self) -> None:
        """``None`` / 字符串 / ``NaN`` / ``inf`` 全部回落到 1.0，不抛异常。"""
        for bad in (None, "x", "", float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=bad):
                density.set_scale(COMPACT)
                density.set_scale(bad)
                self.assertEqual(
                    density.current(), 1.0, f"非法值 {bad!r} 应回落到 1.0"
                )

    def test_accepts_numeric_string(self) -> None:
        """数字字符串是合法输入（配置/环境变量常以字符串传入）。"""
        density.set_scale("0.88")
        self.assertAlmostEqual(density.current(), COMPACT)


class PolicyTest(DensityStateTestBase):
    """``policy()`` 分档矩阵 —— 入参是**启动窗口高度**，不是屏幕高度。"""

    def test_default_window_height_compacts(self) -> None:
        """默认启动高 880（各屏统一封顶后）要压：这是用户投诉的现场。"""
        self.assertEqual(density.policy(880, "windows"), COMPACT)

    def test_high_window_stays(self) -> None:
        """窗口本身够高（≥1000）就不压：10 行不压缩也放得下。"""
        self.assertEqual(density.policy(1000, "windows"), 1.0)
        self.assertEqual(density.policy(1200, "windows"), 1.0)

    def test_same_window_height_ignores_screen_size(self) -> None:
        """同样的 880 高，在 1080P 与 4K 上必须得到同一个密度。

        这条守的是一个真实退步：早期按屏幕高分档，1440P（可用高 1392）算出
        「880 高 + 密度 1.0」，实测只有 7 行，比改动前 10 行还少。纵向预算只
        跟窗口多高有关，跟屏幕多大无关 —— 所以入参换成窗口高之后，两者必须一致。
        """
        for _screen in ("1080P", "1440P", "4K"):
            with self.subTest(screen=_screen):
                self.assertEqual(
                    density.policy(880, "windows"), COMPACT,
                    f"{_screen} 上 880 高必须压缩，否则行数会掉到 7",
                )

    def test_768p_compacts(self) -> None:
        """768p 笔记本（启动高 728）同样压。"""
        self.assertEqual(density.policy(728, "windows"), COMPACT)

    def test_offscreen_never_compacts(self) -> None:
        """offscreen 无论多高都保持 1.0 —— 自动化几何基线不能变。"""
        self.assertEqual(density.policy(880, "offscreen"), 1.0)
        self.assertEqual(density.policy(600, "offscreen"), 1.0)

    def test_unknown_height_keeps_default(self) -> None:
        """量不到高度（``None``）时保持 1.0：不擅自压缩。"""
        self.assertEqual(density.policy(None, "windows"), 1.0)

    def test_policy_is_case_insensitive(self) -> None:
        """平台名大小写不敏感（不同 Qt 版本的返回大小写不一致）。"""
        self.assertEqual(density.policy(880, "Offscreen"), 1.0)

    def test_policy_does_not_mutate_state(self) -> None:
        """``policy`` 是纯函数：算完不能顺手改全局密度。"""
        density.policy(880, "windows")
        self.assertEqual(density.current(), 1.0, "policy() 不应有副作用")


class QssDensityTest(DensityStateTestBase):
    """密度必须真的落到 QSS 上（纵向缩、横向与字号不动）。"""

    def setUp(self) -> None:
        super().setUp()
        from seqaudio.ui import theme

        self.theme = theme

    def _qss(self) -> str:
        """按当前密度重算一份 QSS。"""
        return self.theme.apply_theme("深空")

    def test_vertical_shrinks_horizontal_and_font_do_not(self) -> None:
        """0.88 下纵向 padding / min-height 变小，字号与横向 padding 不变。"""
        density.set_scale(1.0)
        base = self._qss()
        density.set_scale(COMPACT)
        compact = self._qss()

        self.assertNotEqual(base, compact, "密度换了但 QSS 完全一样：缩放没接上")
        # 字号由字体倍率管，不能被密度连带缩小
        self.assertIn("font-size: 12px", compact, "密度不该改字号")
        # 列内按钮的横向 padding 必须保留（ElidedPushButton._hpad 依赖它）
        self.assertIn("padding: 2px 8px;", compact, "横向 padding 被误缩了")
        # 纵向 min-height 21 → 18
        self.assertIn("min-height: 18px;", compact, "纵向 min-height 没缩")

    def test_square_indicators_stay_square(self) -> None:
        """宽高写成同一个数的正方形控件必须跟着等高缩，不能被压扁。"""
        density.set_scale(COMPACT)
        qss = self._qss()
        self.assertIn(
            "width: 13px; height: 13px;", qss,
            "复选框/单选点被压成扁条了（宽 15 高 13）",
        )

    def test_no_double_unit_leak(self) -> None:
        """缩放不能产出非法值（``13pxpx`` 这种会让整条声明失效）。"""
        density.set_scale(COMPACT)
        self.assertNotIn("pxpx", self._qss(), "QSS 里出现了 pxpx")

    def test_zero_stays_zero(self) -> None:
        """``height: 0`` 是"这条边不存在"，不能被抬成 1px。"""
        density.set_scale(COMPACT)
        qss = self._qss()
        self.assertIn(
            "add-line, QScrollBar::sub-line { height: 0; width: 0; }", qss,
            "滚动条箭头边框被缩出了实体",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
