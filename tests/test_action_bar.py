"""工具栏八列分区回归：分列结构、语义分组、窄窗省略、最小窗表格行数。

    python -m pytest tests/test_action_bar.py -q

为什么单独一个文件
------------------
`_build_action_bar()` 的约束不是"好看"，是**可测量的空间关系**：

* 列数 = 8、每列 ≤ 2 个按钮 —— 列高由按钮最多的列决定，
  一旦某列塞进第 3 个按钮，功能区从 85 px 涨到 117 px，
  1040×720 下曲库表格会从 3 行掉到 2 行（既有基线，见 test_ui_adaptive）；
* 八列标题必须都有译文 —— 缺 key 会静默回退中文，8 种语言里 7 种印错；
* 长语言（俄/法）在最小窗下会超宽 —— 必须走省略号而不是硬裁文字。

这三条都属于"改一行布局就悄悄破掉"的类型，所以钉成测试。
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtCore import QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QFrame, QLabel  # noqa: E402

from seqaudio.core.config import Settings  # noqa: E402
from seqaudio.ui import i18n, theme  # noqa: E402
from seqaudio.ui.main_window import MainWindow, MIN_ACTION_BAR_HEIGHT_OK  # noqa: E402
from seqaudio.ui.widgets import ElidedPushButton  # noqa: E402

#: 列标题 key —— 顺序即从左到右的视觉顺序
COLUMN_KEYS = (
    "action_col_import",
    "action_col_list",
    "action_col_playlist",
    "action_col_process",
    "action_col_write",
    "action_col_check",
    "action_col_danger",
    "action_col_view",
)

#: 每列应含的按钮属性名（顺序即自上而下）
EXPECTED_COLUMNS = {
    "action_col_import": ("btn_add_files", "btn_add_folder"),
    "action_col_list": ("btn_remove", "btn_clear"),
    "action_col_playlist": ("btn_playlist",),
    "action_col_process": ("btn_auto", "btn_local"),
    "action_col_write": ("btn_save_all", "btn_stop"),
    "action_col_check": ("btn_dedup", "btn_auth"),
    "action_col_danger": ("btn_cleanup", "btn_delete_selected"),
    "action_col_view": ("btn_more", "btn_toggle_panel"),
}

#: 危险操作必须同时挂 danger 样式（二次确认之外的视觉防线）
DANGER_BUTTONS = ("btn_cleanup", "btn_delete_selected")

MIN_SIZE = (1040, 720)


def pump(ms: int = 40) -> None:
    from PySide6.QtCore import QEventLoop, QTimer

    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


class ActionBarTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        instance = QApplication.instance()
        cls.app = instance if instance is not None else QApplication([])
        cls.window = MainWindow(
            Settings(offline_mode=True, online_enabled=False,
                     playback_restore_session=False)
        )
        cls.window.show()
        cls.app.processEvents()

    @classmethod
    def tearDownClass(cls) -> None:
        # 必须显式 shutdown 桥接：它负责关掉引擎输出流、摘掉 devices 层的
        # 「正在播放」钩子。漏了会留下一条开着的设备流，导致后续播放类用例
        # -9985 设备占用（症状是「单独跑过、一起跑失败」）。
        try:
            cls.window.player_bridge.shutdown()
        except Exception:  # noqa: BLE001 - 收尾失败不该让用例结果变红
            pass
        # 只 hide() 会把窗口留在进程里：主窗口往 QApplication 上装了 eventFilter，
        # 每多一个存活窗口就多一条事件路径，反复构造累积到一定数量会让事件分发
        # 进入 Qt 内部死循环（症状是别的文件静默挂死，与本文件毫无关联）。
        # DeferredDelete 不属于 posted event 的默认类型，必须显式派发。
        # 先摘应用级过滤器再销毁：QApplication 持有强引用，不摘的话窗口销毁后
        # 过滤器仍会收到事件，eventFilter 访问已释放的表格视口 → 段错误。
        try:
            cls.window.detach_global_event_filter()
        except Exception:  # noqa: BLE001
            pass
        cls.window.hide()
        cls.window.deleteLater()
        cls.app.sendPostedEvents(None, QEvent.DeferredDelete)
        cls.app.processEvents()

    def setUp(self) -> None:
        self.window.apply_language("zh_CN")
        self.window.resize(1420, 1000)
        pump()

    # ---------------------------------------------------------- 结构

    def _columns(self, window: MainWindow | None = None) -> list[QFrame]:
        """按 x 坐标从左到右排序返回列容器。"""
        win = window or self.window
        cols = [
            c for c in win.findChildren(QFrame)
            if c.objectName() == "actionColumn"
        ]
        cols.sort(key=lambda c: c.mapTo(win, c.rect().topLeft()).x())
        return cols

    def test_eight_columns(self) -> None:
        """列数必须是 8：多一列/少一列都会改变列高与表格行数。"""
        self.assertEqual(len(self._columns()), 8)

    def test_column_titles_in_order(self) -> None:
        """八列标题从左到右与设计一致，且都不回退成 key 本身。"""
        titles = []
        for col in self._columns():
            labels = col.findChildren(QLabel)
            self.assertTrue(labels, "列里没有标题 QLabel")
            titles.append(labels[0].text())

        expected = [i18n.tr(k) for k in COLUMN_KEYS]
        self.assertEqual(titles, expected)
        for key in COLUMN_KEYS:
            text = i18n.tr(key)
            self.assertNotEqual(text, key, f"{key} 缺译文，界面会印出 key")

    def test_column_membership(self) -> None:
        """每列的按钮集合与顺序与设计一致（这是"语义相邻"的落地）。"""
        for key, names in EXPECTED_COLUMNS.items():
            col = self._column_of(key)
            labels = col.findChildren(QLabel)
            self.assertEqual(labels[0].text(), i18n.tr(key))

            btns = [b for b in col.findChildren(ElidedPushButton)]
            # findChildren 的返回顺序即创建顺序，与 addWidget 顺序一致
            self.assertEqual(
                [b.text() for b in btns],
                [getattr(self.window, n).text() for n in names],
                f"{key} 列的按钮与设计不符",
            )

    def _column_of(self, key: str) -> QFrame:
        for col in self._columns():
            labels = col.findChildren(QLabel)
            if labels and labels[0].text() == i18n.tr(key):
                return col
        raise AssertionError(f"找不到标题为 {key} 的列")

    def test_no_column_exceeds_two_buttons(self) -> None:
        """每列 ≤ 2 个：第 3 个按钮会把功能区从 85 px 抬到 117 px。"""
        for col in self._columns():
            n = len(col.findChildren(ElidedPushButton))
            labels = col.findChildren(QLabel)
            title = labels[0].text() if labels else "?"
            self.assertLessEqual(n, 2, f"列「{title}」有 {n} 个按钮，超过 2 个")

    def test_all_fifteen_buttons_present(self) -> None:
        """八列合起来必须覆盖原有 15 个入口，一个都不能丢。"""
        names = [n for group in EXPECTED_COLUMNS.values() for n in group]
        self.assertEqual(len(names), 15)
        for name in names:
            btn = getattr(self.window, name)
            self.assertIsInstance(btn, ElidedPushButton)
            self.assertTrue(btn.text(), f"{name} 文案为空")
            self.assertIn(btn, self.window._i18n_buttons, f"{name} 未登记 i18n")

    def test_danger_buttons_keep_danger_style(self) -> None:
        for name in DANGER_BUTTONS:
            self.assertEqual(
                getattr(self.window, name).objectName(), "danger",
                f"{name} 丢了 danger 样式，危险操作会被当成普通按钮",
            )

    def test_primary_actions_marked(self) -> None:
        """主流程与去重必须是 primary：用户一眼要能看出"先点这个"。"""
        self.assertEqual(self.window.btn_auto.objectName(), "primary")
        self.assertEqual(self.window.btn_dedup.objectName(), "primary")

    # ---------------------------------------------------------- 空间

    def test_bar_height_within_budget(self) -> None:
        """功能区高度 ≤ 预算值，否则最小窗下曲库表格会少一行。"""
        cols = self._columns()
        bar = cols[0].parentWidget()
        self.assertLessEqual(
            bar.sizeHint().height(), MIN_ACTION_BAR_HEIGHT_OK,
            f"功能区需要 {bar.sizeHint().height()}px，"
            f"超过 {MIN_ACTION_BAR_HEIGHT_OK}px 会挤掉表格行",
        )

    def test_columns_equal_height(self) -> None:
        """八列等高：高低参差比原来的横排更乱。"""
        heights = {c.height() for c in self._columns()}
        self.assertEqual(len(heights), 1, f"列高不一致：{heights}")

    def test_columns_do_not_overlap(self) -> None:
        """列矩形互不重叠、且都落在窗口内。"""
        spans = []
        for col in self._columns():
            left = col.mapTo(self.window, col.rect().topLeft()).x()
            spans.append((left, left + col.width()))
        for i, (_, right) in enumerate(spans):
            for left2, _ in spans[i + 1:]:
                self.assertLessEqual(right, left2 + 1, "有两列发生水平重叠")
        self.assertLessEqual(spans[-1][1], self.window.width(), "最右列超出窗口")

    def test_view_column_pinned_right(self) -> None:
        """「视图」列（更多/侧栏）必须贴右边缘，且与前一组拉开距离。

        前七列都是「对曲库做事」，贴左成组；更多/侧栏是全局辅助入口，
        不该混在功能流里。这条断言守三件事：贴右、右侧无余量、与左侧有间隙。
        """
        for loc in ("zh_CN", "ru", "fr", "de"):
            self.window.apply_language(loc)
            pump(25)
            for width in (1420, 1080, 1040):
                self.window.resize(width, 720)
                pump(30)
                cols = self._columns()
                bar = cols[0].parentWidget()
                bar_right = (
                    bar.mapTo(self.window, bar.rect().topLeft()).x() + bar.width()
                )

                def span(col):
                    left = col.mapTo(self.window, col.rect().topLeft()).x()
                    return left, left + col.width()
                left, right = span(cols[-1])
                self.assertLessEqual(
                    abs(bar_right - right), 2,
                    f"{loc} w={width} 最右列右边距 {bar_right - right}px，没有贴右",
                )
                gap = left - span(cols[-2])[1]
                self.assertGreaterEqual(
                    gap, 20,
                    f"{loc} w={width} 两组间隙只有 {gap}px，左右分组看不出来",
                )

    # ---------------------------------------------------------- 语言

    def test_eight_locales_render(self) -> None:
        """8 种语言下：标题、按钮全有文字；放不下时走省略号而非硬裁。"""
        for loc in i18n.locale_names():
            self.window.apply_language(loc)
            pump(25)
            self.window.resize(*MIN_SIZE)
            pump(25)

            labels = [
                col.findChildren(QLabel)[0].text() for col in self._columns()
            ]
            self.assertTrue(all(labels), f"{loc} 有列标题为空")

            for col in self._columns():
                for btn in col.findChildren(ElidedPushButton):
                    self.assertTrue(btn.text(), f"{loc} 有按钮文案为空")
                    # tooltip 首行必须是完整文案：被省略时这是唯一确认途径
                    self.assertTrue(
                        btn.toolTip().startswith(btn.full_text()),
                        f"{loc}「{btn.full_text()}」的 tooltip 未以完整文案开头",
                    )

    def test_elided_text_never_hard_clipped(self) -> None:
        """按钮变窄时 displayed_text 要么完整、要么带省略号。"""
        self.window.apply_language("ru")   # 俄语最长，最容易触发省略
        pump(25)
        self.window.resize(*MIN_SIZE)
        pump(25)

        checked = 0
        for col in self._columns():
            for btn in col.findChildren(ElidedPushButton):
                shown = btn.displayed_text()
                full = btn.full_text()
                if not shown:
                    continue   # 窄到连省略号都放不下，属极端情况
                checked += 1
                self.assertTrue(
                    shown == full or shown.endswith("…") or "…" in shown,
                    f"「{full}」被硬裁成「{shown}」，既非完整也非省略",
                )
        self.assertGreater(checked, 0, "没有检查到任何按钮")

    def test_hpad_matches_qss(self) -> None:
        """ElidedPushButton 的 ``_hpad()`` 必须与 QSS padding 一致。

        两处一旦不一致，省略号会算错宽度：算小了会硬裁、算大了会白留空。
        这个耦合没法靠类型系统保证，只能靠断言钉住。
        """
        import re

        btn = self.window.btn_add_files
        self.assertEqual(btn._hpad(), 8, "ElidedPushButton._hpad() 改了")

        qss = theme.QSS
        match = re.search(
            r"QFrame#actionColumn QPushButton\s*\{\{?\s*padding:\s*\d+px\s+(\d+)px",
            qss,
        )
        self.assertIsNotNone(match, "theme.QSS 里找不到 actionColumn 按钮的 padding")
        self.assertEqual(
            int(match.group(1)), btn._hpad(),
            "QSS 的横向 padding 与 ElidedPushButton._hpad() 不一致",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
