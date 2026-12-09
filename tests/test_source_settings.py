"""数据源优先级设置页（P1-1）的构建与保存往返。

覆盖「设置页存的东西，重新载入面板能原样还原」这条闭环 —— 这类往返最容易出错，
因为保存与载入是两段独立代码，任一侧的键名或格式写错都不会报错，只是用户改的
顺序在重启后悄悄失效。

离屏 QApplication，收尾顺序照抄 ``test_ui_modes_independent.py``。
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QListWidgetItem  # noqa: E402

from seqaudio.core.config import Settings  # noqa: E402
from seqaudio.ui import i18n  # noqa: E402


def _make_panel(settings: Settings):
    """建一个离屏设置面板并屏蔽构造期的可写探测与主题应用。

    ``_writable`` 探测会写一个探针文件再删；本机沙箱有删除配额，全量跑时
    会被前面的用例吃满 → 构造处直接 SystemExit。与本次要验的行为无关。
    """
    from seqaudio.ui.main_window import MainWindow
    from seqaudio.ui.settings_panel import SettingsPanel

    writable = mock.patch("seqaudio.core.paths._writable", return_value=True)
    writable.start()
    theme = mock.patch.object(MainWindow, "apply_theme", autospec=True)
    theme.start()
    try:
        return SettingsPanel(settings), (writable, theme)
    finally:
        for patcher in (writable, theme):
            patcher.stop()


class _PanelCase(unittest.TestCase):
    """面板用例基类：提供 QApplication 与干净的收尾。"""

    @classmethod
    def setUpClass(cls) -> None:
        """确保有 QApplication。"""
        instance = QApplication.instance()
        cls.app = instance if instance is not None else QApplication([])

    def setUp(self) -> None:
        """复位语言到断言基线。"""
        i18n.set_locale("zh_CN")
        self._panels: list = []

    def tearDown(self) -> None:
        """销毁面板，顺序照 M1 修好的约定。

        面板本身不是主窗口，但它含 QListWidget 等子控件；统一 deleteLater +
        显式派发 DeferredDelete，避免多个用例累积把后续文件拖挂。
        """
        for widget in self._panels:
            try:
                widget.hide()
                widget.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)
            self.app.processEvents()
        except Exception:  # noqa: BLE001
            pass

    def panel_for(self, settings: Settings):
        """建面板并登记以便收尾。"""
        panel, patchers = _make_panel(settings)
        self._panels.append(panel)
        self.addCleanup(lambda: [patcher.stop() for patcher in patchers])
        return panel

    @staticmethod
    def keys_of(listing) -> list[str]:
        """读出列表里各项的源键（顺序即界面顺序）。"""
        return [str(listing.item(row).data(Qt.UserRole)) for row in range(listing.count())]

    @staticmethod
    def checked_of(listing) -> list[bool]:
        """读出列表里各项的勾选状态。"""
        return [listing.item(row).checkState() == Qt.Checked
                for row in range(listing.count())]


class DefaultsAndParsing(_PanelCase):
    """空配置时的默认展示，以及顺序串的补全。"""

    def test_empty_settings_shows_default_order(self) -> None:
        """空配置 → 列表按内置默认顺序展示，且全部勾选。"""
        panel = self.panel_for(Settings(offline_mode=True))
        listing = panel._source_lists["metadata"]
        self.assertEqual(self.keys_of(listing),
                         ["netmusic", "qqmusic", "musicbrainz", "itunes"])
        self.assertTrue(all(self.checked_of(listing)), "默认全部启用")

    def test_partial_order_is_completed(self) -> None:
        """配置里只写了前两个源 → 缺的源补在末尾，而不是消失。

        这条同时保证「新版新增源」时老配置能看到它 —— 否则用户永远不知道
        多了个可选源。
        """
        settings = Settings(offline_mode=True, metadata_source_order="itunes,qqmusic")
        panel = self.panel_for(settings)
        keys = self.keys_of(panel._source_lists["metadata"])
        self.assertEqual(keys[:2], ["itunes", "qqmusic"])
        self.assertEqual(set(keys), {"netmusic", "qqmusic", "musicbrainz", "itunes"})

    def test_all_groups_present(self) -> None:
        """三组接力链都要建出来：元数据 / 歌词 / 封面。"""
        panel = self.panel_for(Settings(offline_mode=True))
        for group in ("metadata", "lyrics", "cover"):
            with self.subTest(group=group):
                self.assertIn(group, panel._source_lists)
                self.assertGreater(panel._source_lists[group].count(), 1)


class MoveInteraction(_PanelCase):
    """上移 / 下移的同组内移动与边界行为。"""

    def test_move_up_swaps_neighbours(self) -> None:
        """选中第二项上移 → 与前一项交换位置。"""
        panel = self.panel_for(Settings(offline_mode=True))
        listing = panel._source_lists["metadata"]
        listing.setCurrentRow(1)
        panel._move_source(listing, -1)
        self.assertEqual(self.keys_of(listing),
                         ["qqmusic", "netmusic", "musicbrainz", "itunes"])

    def test_move_down_swaps_neighbours(self) -> None:
        """选中第一项下移 → 与后一项交换位置。"""
        panel = self.panel_for(Settings(offline_mode=True))
        listing = panel._source_lists["metadata"]
        listing.setCurrentRow(0)
        panel._move_source(listing, 1)
        self.assertEqual(self.keys_of(listing),
                         ["qqmusic", "netmusic", "musicbrainz", "itunes"])

    def test_move_at_boundary_is_noop(self) -> None:
        """首项上移、末项下移都不改变顺序（不越组、不丢项）。"""
        panel = self.panel_for(Settings(offline_mode=True))
        listing = panel._source_lists["metadata"]
        before = self.keys_of(listing)
        listing.setCurrentRow(0)
        panel._move_source(listing, -1)
        listing.setCurrentRow(listing.count() - 1)
        panel._move_source(listing, 1)
        self.assertEqual(self.keys_of(listing), before)

    def test_move_keeps_check_state(self) -> None:
        """移动时勾选状态跟着搬 —— 否则「已禁用」的项移动后会突然变启用。"""
        panel = self.panel_for(Settings(offline_mode=True))
        listing = panel._source_lists["metadata"]
        listing.item(1).setCheckState(Qt.Unchecked)   # 禁用 qqmusic
        listing.setCurrentRow(1)
        panel._move_source(listing, -1)
        self.assertEqual(self.keys_of(listing)[0], "qqmusic")
        self.assertFalse(self.checked_of(listing)[0], "移动后仍应是禁用状态")


class SaveLoadRoundTrip(_PanelCase):
    """保存 → 读回 → 重建面板，顺序与禁用状态必须一致。"""

    def test_round_trip_preserves_order_and_disabled(self) -> None:
        """改顺序 + 取消勾选 → 保存 → 新面板载入后完全一致。"""
        settings = Settings(offline_mode=True)
        panel = self.panel_for(settings)
        listing = panel._source_lists["metadata"]
        listing.setCurrentRow(2)          # musicbrainz
        panel._move_source(listing, -1)   # 上移一格
        listing.item(1).setCheckState(Qt.Unchecked)   # 禁用第二项

        target = Settings()
        panel.apply_to(target)
        expected_order = self.keys_of(listing)
        expected_disabled = [key for key, ok in
                             zip(expected_order, self.checked_of(listing)) if not ok]
        self.assertEqual(target.metadata_source_order, ",".join(expected_order))
        self.assertEqual(target.metadata_sources_disabled, ",".join(expected_disabled))

        reloaded = self.panel_for(target)
        listing2 = reloaded._source_lists["metadata"]
        self.assertEqual(self.keys_of(listing2), expected_order,
                         "重新载入后顺序必须一致")
        self.assertEqual(
            [key for key, ok in zip(self.keys_of(listing2), self.checked_of(listing2))
             if not ok],
            expected_disabled,
            "重新载入后禁用状态必须一致")

    def test_disabled_survives_multiple_saves(self) -> None:
        """连续两次保存不改变结果（幂等）。

        非幂等的保存会让用户在反复打开设置面板时看到顺序「自己动了」。
        """
        panel = self.panel_for(Settings(offline_mode=True))
        listing = panel._source_lists["lyrics"]
        listing.item(0).setCheckState(Qt.Unchecked)
        first = Settings()
        panel.apply_to(first)
        second = Settings()
        panel.apply_to(second)
        self.assertEqual(first.lyrics_source_order, second.lyrics_source_order)
        self.assertEqual(first.lyrics_sources_disabled,
                         second.lyrics_sources_disabled)
        self.assertEqual(first.lyrics_sources_disabled, "netmusic")

    def test_groups_are_independent(self) -> None:
        """三组互不串味：改元数据顺序不影响歌词与封面字段。"""
        panel = self.panel_for(Settings(offline_mode=True))
        listing = panel._source_lists["metadata"]
        listing.setCurrentRow(0)
        panel._move_source(listing, 1)
        target = Settings()
        panel.apply_to(target)
        self.assertEqual(target.lyrics_source_order,
                         ",".join(self.keys_of(panel._source_lists["lyrics"])))
        self.assertEqual(target.cover_source_order,
                         ",".join(self.keys_of(panel._source_lists["cover"])))
        # 元数据确实变了，另两组仍在内置默认顺序上
        self.assertEqual(target.lyrics_source_order, "netmusic,qqmusic,lrclib")


class TextCoverage(unittest.TestCase):
    """新增文案必须 8 语言全有值。"""

    KEYS = (
        "source_page_title", "source_group_metadata", "source_group_lyrics",
        "source_group_cover", "source_netmusic", "source_qqmusic",
        "source_musicbrainz", "source_itunes", "source_lrclib",
        "source_coverart", "source_candidate", "source_move_up",
        "source_move_down", "source_disabled_hint",
    )

    def test_every_locale_has_text(self) -> None:
        """逐语言逐键断言非空，并确认语言集合一致。"""
        for key in self.KEYS:
            entry = i18n._TRANSLATIONS.get(key)
            self.assertIsNotNone(entry, f"缺词条 {key}")
            assert entry is not None
            self.assertEqual(sorted(entry), sorted(i18n.LOCALE_NAMES),
                             f"{key} 的语言集合不一致")
            for locale, text in entry.items():
                self.assertTrue(str(text).strip(), f"{key} 的 {locale} 译文为空")


if __name__ == "__main__":
    unittest.main(verbosity=2)
