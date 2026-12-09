"""D0 查重的界面接线（P0-4 ②③）用例。

**全部离线**：``acoustid`` 的四个外部交互点（``available`` / ``fingerprint_file``
/ ``lookup`` / ``HttpClient``）全部打桩，不联网、不需要真 fpcalc。

覆盖三块：
1. **阶段文案序号**：序号由模板拼、分母跟实际阶段序列走。这是本轮最容易错的地方
   —— 旧版把「N/4」写死在 8 语言译文里，加 D0 后所有语言都会永久显示错号。
2. **``_collect_recording_ids``** 的四类错误处置：配置类整批中止（只报一次）、
   限流停止后续但保留已拿到、网络类跳过该首继续。
3. **``run_dedup`` 的降级**：缺 fpcalc / 缺 key 时只关 D0 这一档，查重主体照常启动。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtWidgets import QApplication  # noqa: E402

from seqaudio.core.config import Settings  # noqa: E402
from seqaudio.core.dedup import DedupOptions  # noqa: E402
from seqaudio.core.model import AudioInfo, Tags, Track  # noqa: E402
from seqaudio.net import acoustid  # noqa: E402
from seqaudio.ui import i18n  # noqa: E402


def _track(path: Path) -> Track:
    """构造一条只提供路径的 Track（D0 阶段只需要路径）。"""
    return Track(path=path, info=AudioInfo(duration=120.0),
                 original=Tags(), working=Tags())


def _worker(tracks: list[Track], *, include: bool, key: str = "k-123"):
    """造一个未启动的 ``DedupScanWorker``（不 ``start()``，只调普通方法）。"""
    from seqaudio.ui.worker import DedupScanWorker

    options = DedupOptions(ffmpeg=None, include_acoustid=include)
    settings = Settings(acoustid_key=key, offline_mode=True)
    return DedupScanWorker(tracks, options, None, settings)


class _TmpCase(unittest.TestCase):
    """提供临时目录与 QApplication 基座。"""

    @classmethod
    def setUpClass(cls) -> None:
        """确保有 QApplication（QThread 需要）。"""
        instance = QApplication.instance()
        cls.app = instance if instance is not None else QApplication([])

    def setUp(self) -> None:
        """建临时目录并复位语言。"""
        self._tmp = tempfile.mkdtemp(prefix="seq_d0ui_")
        self.addCleanup(shutil.rmtree, self._tmp, True)
        self.root = Path(self._tmp)
        i18n.set_locale("zh_CN")


class PhaseNumbering(_TmpCase):
    """阶段序号必须来自实际阶段序列，而不是写死的译文。"""

    def test_d0_off_has_four_phases(self) -> None:
        """D0 关闭 → 4 阶段：build 是「阶段 1/4」、meta 是「阶段 4/4」。"""
        worker = _worker([], include=False)
        self.assertEqual(worker._phase_text("build"), "阶段 1/4 · 构建比较节点")
        self.assertEqual(worker._phase_text("meta"), "阶段 4/4 · 标签与文件名")

    def test_d0_on_has_five_phases(self) -> None:
        """D0 开启 → 5 阶段：acoustid 是「阶段 1/5」、meta 是「阶段 5/5」。

        分母必须跟着实际序列变成 5，否则用户看到「阶段 1/4」之后又出现
        「阶段 5/5」，会以为进度条坏了。
        """
        worker = _worker([], include=True)
        self.assertEqual(worker._phase_text("acoustid"), "阶段 1/5 · 指纹库匹配")
        self.assertEqual(worker._phase_text("build"), "阶段 2/5 · 构建比较节点")
        self.assertEqual(worker._phase_text("meta"), "阶段 5/5 · 标签与文件名")

    def test_acoustid_absent_when_disabled(self) -> None:
        """D0 关闭时 acoustid 不在序列里，未知键原样返回（不拼出「阶段 0/4」）。"""
        worker = _worker([], include=False)
        self.assertEqual(worker._phase_text("acoustid"), "acoustid")

    def test_unknown_phase_falls_back_to_key(self) -> None:
        """未知键原样返回：显示英文键名比空白或崩溃好排查。"""
        worker = _worker([], include=False)
        self.assertEqual(worker._phase_text("nonexistent"), "nonexistent")

    def test_every_locale_renders_prefix_correctly(self) -> None:
        """8 语言都要出「自己的序数词 + 正确序号」，不能回落到中文。

        序号模板化之后，这一条代替了原来「每条译文各写一遍 N/4」的验证。
        """
        worker = _worker([], include=True)
        original = i18n.current()
        try:
            for locale in i18n.LOCALE_NAMES:
                i18n.set_locale(locale)
                with self.subTest(locale=locale):
                    text = worker._phase_text("build")
                    self.assertIn("2/5", text, f"{locale} 序号不对：{text}")
        finally:
            i18n.set_locale(original)


class CollectRecordingIds(_TmpCase):
    """``_collect_recording_ids`` 的四类错误处置。"""

    def _make_tracks(self, count: int) -> list[Track]:
        """造 ``count`` 个真实存在的占位文件与对应 Track。"""
        tracks = []
        for index in range(count):
            path = self.root / f"song{index}.flac"
            path.write_bytes(b"x" * 16)
            tracks.append(_track(path))
        return tracks

    def _run(self, worker, cancelled=lambda: False):
        """跑一次收集，返回 ``(结果, 进度调用列表)``。"""
        progress: list[tuple[str, int, int]] = []
        result = worker._collect_recording_ids(
            cancelled, lambda phase, done, total: progress.append((phase, done, total)))
        return result, progress

    def test_returns_best_match_per_track(self) -> None:
        """每首取 score 最高的那个 recording id（lookup 已按降序返回）。"""
        tracks = self._make_tracks(2)
        worker = _worker(tracks, include=True)
        with mock.patch.object(acoustid, "fingerprint_file",
                              return_value=acoustid.Fingerprint(120.0, "FP")), \
                mock.patch.object(acoustid, "lookup", return_value=[
                    acoustid.AcoustIdMatch("rec-best", 0.98, "T", "A"),
                    acoustid.AcoustIdMatch("rec-worse", 0.42, "T", "A"),
                ]):
            result, progress = self._run(worker)
        self.assertEqual(len(result), 2)
        self.assertEqual(set(result.values()), {"rec-best"})
        self.assertTrue(progress, "应通过 on_progress 上报进度")
        self.assertTrue(all(phase == "acoustid" for phase, _, _ in progress))

    def test_missing_key_aborts_with_single_failure(self) -> None:
        """``ACOUSTID_NO_KEY`` → 返回空字典，且 ``failed`` 只发一次。

        为什么必须只发一次：配置错是全局性的，每首报一次会连弹几十条同样的
        消息，用户只能强行关窗。
        """
        tracks = self._make_tracks(3)
        worker = _worker(tracks, include=True, key="")
        failures: list[str] = []
        worker.failed.connect(failures.append)
        with mock.patch.object(acoustid, "fingerprint_file",
                              return_value=acoustid.Fingerprint(120.0, "FP")), \
                mock.patch.object(acoustid, "lookup",
                                  side_effect=acoustid.AcoustIdError(
                                      acoustid.ACOUSTID_NO_KEY)) as lookup:
            result, _ = self._run(worker)
        self.assertEqual(result, {})
        self.assertEqual(failures, [acoustid.ACOUSTID_NO_KEY], "配置错只能报一次")
        self.assertEqual(lookup.call_count, 1, "中止后不得继续查询")

    def test_rate_limited_keeps_partial_results(self) -> None:
        """限流 → 停止后续查询，但保留已拿到的结果。

        继续轰 429 只会被更长时间封，而已经算出来的那些是白算——两个都不能丢。
        """
        tracks = self._make_tracks(3)
        worker = _worker(tracks, include=True)
        calls: list[int] = []

        def fake_lookup(client, fp, key, **_kwargs):
            """第一次成功，第二次开始限流。"""
            calls.append(1)
            if len(calls) == 1:
                return [acoustid.AcoustIdMatch("rec-1", 0.9)]
            raise acoustid.AcoustIdError(acoustid.ACOUSTID_RATE_LIMITED)

        with mock.patch.object(acoustid, "fingerprint_file",
                              return_value=acoustid.Fingerprint(120.0, "FP")), \
                mock.patch.object(acoustid, "lookup", side_effect=fake_lookup):
            result, _ = self._run(worker)
        self.assertEqual(list(result.values()), ["rec-1"], "已拿到的那条必须保留")
        self.assertEqual(len(calls), 2, "限流后应立即停止，不再查第三首")

    def test_network_error_skips_track_and_continues(self) -> None:
        """网络异常 → 跳过该首，后面的继续查（多半只是抖动）。"""
        tracks = self._make_tracks(3)
        worker = _worker(tracks, include=True)
        calls: list[int] = []

        def fake_lookup(client, fp, key, **_kwargs):
            """第一首网络失败，其余成功。"""
            calls.append(1)
            if len(calls) == 1:
                raise acoustid.AcoustIdError(acoustid.ACOUSTID_NETWORK)
            return [acoustid.AcoustIdMatch(f"rec-{len(calls)}", 0.9)]

        with mock.patch.object(acoustid, "fingerprint_file",
                              return_value=acoustid.Fingerprint(120.0, "FP")), \
                mock.patch.object(acoustid, "lookup", side_effect=fake_lookup):
            result, _ = self._run(worker)
        self.assertEqual(len(calls), 3, "网络错误不得中止整批")
        self.assertEqual(len(result), 2, "失败那首不进结果，其余两首都在")

    def test_track_without_fingerprint_is_skipped(self) -> None:
        """算不出指纹的曲目直接跳过，不浪费一次查询。"""
        tracks = self._make_tracks(2)
        worker = _worker(tracks, include=True)
        with mock.patch.object(acoustid, "fingerprint_file", return_value=None), \
                mock.patch.object(acoustid, "lookup") as lookup:
            result, _ = self._run(worker)
        self.assertEqual(result, {})
        lookup.assert_not_called()

    def test_cancel_stops_collection(self) -> None:
        """用户中途停止 → 立即收手，不查完剩下的。"""
        tracks = self._make_tracks(5)
        worker = _worker(tracks, include=True)
        with mock.patch.object(acoustid, "fingerprint_file",
                              return_value=acoustid.Fingerprint(120.0, "FP")) as fp, \
                mock.patch.object(acoustid, "lookup",
                                  return_value=[acoustid.AcoustIdMatch("rec", 0.9)]):
            self._run(worker, cancelled=lambda: True)
        self.assertEqual(fp.call_count, 0, "取消后不该再算任何指纹")


class RunDedupDegradation(_TmpCase):
    """缺依赖时只关 D0，查重主体照常启动。"""

    def _window(self):
        """建一个真主窗口（不显示），并屏蔽无关的构造期副作用。"""
        from seqaudio.ui.main_window import MainWindow

        writable = mock.patch("seqaudio.core.paths._writable", return_value=True)
        writable.start()
        self.addCleanup(writable.stop)
        theme = mock.patch.object(MainWindow, "apply_theme", autospec=True)
        theme.start()
        self.addCleanup(theme.stop)
        window = MainWindow(Settings(offline_mode=True, online_enabled=False,
                                     ui_close_action="quit"))
        self.addCleanup(self._dispose, window)
        # 只放两首占位曲目，避免真去扫盘
        for index in range(2):
            path = self.root / f"t{index}.flac"
            path.write_bytes(b"x" * 8)
            window.model.add_tracks([_track(path)])
        return window

    def _dispose(self, window) -> None:
        """照 M1 修好的顺序收尾，避免窗口累积拖挂其它文件。"""
        try:
            window.player_bridge.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            window.detach_global_event_filter()
        except Exception:  # noqa: BLE001
            pass
        try:
            window.hide()
            window.deleteLater()
            from PySide6.QtCore import QEvent

            self.app.sendPostedEvents(None, QEvent.DeferredDelete)
            self.app.processEvents()
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _settings(**kwargs):
        """构造一份启用 D0 的设置；未指定项用安全默认值。"""
        base = dict(offline_mode=True, online_enabled=False,
                    dedup_include_acoustid=True)
        base.update(kwargs)
        return Settings(**base)

    def test_missing_fpcalc_disables_d0_but_still_scans(self) -> None:
        """缺 fpcalc → 弹说明、关掉 D0、**仍然启动**查重。

        整批中止等于因为一个可选增强把主功能也废掉：用户要的查重还是得出结果，
        只是少了最强那档。
        """
        from PySide6.QtWidgets import QMessageBox

        window = self._window()
        window.settings = self._settings(acoustid_key="k-123")
        with mock.patch.object(acoustid, "available", return_value=False), \
                mock.patch.object(QMessageBox, "information") as info, \
                mock.patch("seqaudio.ui.main_window.DedupScanWorker") as worker_cls:
            window.run_dedup()
        info.assert_called_once()
        self.assertFalse(worker_cls.call_args.args[1].include_acoustid,
                         "缺 fpcalc 时必须把 D0 关掉")
        worker_cls.assert_called_once()
        worker_cls.return_value.start.assert_called_once()

    def test_missing_key_disables_d0_but_still_scans(self) -> None:
        """有 fpcalc 但没 Key → 同样只关 D0，查重照跑。"""
        from PySide6.QtWidgets import QMessageBox

        window = self._window()
        window.settings = self._settings(acoustid_key="")
        with mock.patch.object(acoustid, "available", return_value=True), \
                mock.patch.object(QMessageBox, "information") as info, \
                mock.patch("seqaudio.ui.main_window.DedupScanWorker") as worker_cls:
            window.run_dedup()
        info.assert_called_once()
        self.assertFalse(worker_cls.call_args.args[1].include_acoustid)
        worker_cls.return_value.start.assert_called_once()

    def test_full_dependencies_keep_d0_enabled(self) -> None:
        """fpcalc 与 key 都在 → 不弹提示、D0 保持开启。"""
        from PySide6.QtWidgets import QMessageBox

        window = self._window()
        window.settings = self._settings(acoustid_key="k-123")
        with mock.patch.object(acoustid, "available", return_value=True), \
                mock.patch.object(QMessageBox, "information") as info, \
                mock.patch("seqaudio.ui.main_window.DedupScanWorker") as worker_cls:
            window.run_dedup()
        info.assert_not_called()
        self.assertTrue(worker_cls.call_args.args[1].include_acoustid)


class SettingsPanelGating(_TmpCase):
    """设置页的置灰与即时解锁 —— 用户不该为「填了 key 却没生效」困惑。"""

    def _panel(self, *, available: bool, key: str = ""):
        """按指定的 fpcalc 可用性与 key 建一个设置面板。"""
        from seqaudio.ui.settings_panel import SettingsPanel

        patcher = mock.patch.object(acoustid, "available", return_value=available)
        patcher.start()
        self.addCleanup(patcher.stop)
        return SettingsPanel(Settings(offline_mode=True, acoustid_key=key))

    def test_disabled_when_tool_missing(self) -> None:
        """缺 fpcalc → D0 复选框置灰，tooltip 指明放哪、要重启。"""
        panel = self._panel(available=False, key="k")
        self.assertFalse(panel.dedup_acoustid_check.isEnabled())
        self.assertIn("fpcalc", panel.dedup_acoustid_check.toolTip())

    def test_disabled_when_key_missing(self) -> None:
        """有 fpcalc 但没 key → 仍置灰（两个条件是与关系）。"""
        panel = self._panel(available=True, key="")
        self.assertFalse(panel.dedup_acoustid_check.isEnabled())

    def test_enabled_when_both_present(self) -> None:
        """两个条件都满足 → 可用。"""
        panel = self._panel(available=True, key="k-123")
        self.assertTrue(panel.dedup_acoustid_check.isEnabled())

    def test_typing_key_unlocks_immediately(self) -> None:
        """刚填进输入框的 key 应立即解锁 D0，不必先点保存。

        为什么必须读输入框而不是 settings：用户填完 key 的第一反应是回头看
        那个灰着的复选框能不能点了。读 settings（还是旧值）会让它一直灰着，
        用户会认为「填了没用」，然后去翻文档而不是点保存。
        """
        panel = self._panel(available=True, key="")
        self.assertFalse(panel.dedup_acoustid_check.isEnabled())
        panel.acoustid_key_edit.setText("fresh-key")
        panel._on_acoustid_key_changed()
        self.assertTrue(panel.dedup_acoustid_check.isEnabled())
        panel.acoustid_key_edit.setText("")
        panel._on_acoustid_key_changed()
        self.assertFalse(panel.dedup_acoustid_check.isEnabled())

    def test_key_loses_checkbox_when_gate_closes(self) -> None:
        """条件不再满足时要把勾去掉，避免「条件恢复后 D0 突然自己打开」。"""
        panel = self._panel(available=True, key="k-123")
        panel.dedup_acoustid_check.setChecked(True)
        panel.acoustid_key_edit.setText("")
        panel._on_acoustid_key_changed()
        self.assertFalse(panel.dedup_acoustid_check.isChecked())

    def test_save_collects_key_and_flag(self) -> None:
        """保存时把 key（去空白）与 D0 开关写进 Settings。"""
        panel = self._panel(available=True, key="")
        panel.acoustid_key_edit.setText("  spaced-key  ")
        panel.dedup_acoustid_check.setChecked(True)
        target = Settings()
        panel.apply_to(target)
        self.assertEqual(target.acoustid_key, "spaced-key")
        self.assertTrue(target.dedup_include_acoustid)

    def test_key_field_hides_text(self) -> None:
        """key 输入框必须用密码回显：凭据摆在界面上会被截图泄露。"""
        from PySide6.QtWidgets import QLineEdit

        panel = self._panel(available=True, key="k-123")
        self.assertEqual(panel.acoustid_key_edit.echoMode(), QLineEdit.Password)


class SettingsTextCoverage(unittest.TestCase):
    """新增 7 条文案必须 8 语言全有值。"""

    KEYS = (
        "dedup_phase_acoustid",
        "dedup_phase_prefix",
        "dedup_include_acoustid",
        "dedup_acoustid_unavailable",
        "dedup_acoustid_no_key",
        "acoustid_key_label",
        "acoustid_key_hint",
    )

    def test_every_locale_has_text(self) -> None:
        """逐语言逐键断言非空，并确认语言集合与 LOCALE_NAMES 一致。"""
        for key in self.KEYS:
            entry = i18n._TRANSLATIONS.get(key)
            self.assertIsNotNone(entry, f"缺词条 {key}")
            assert entry is not None
            self.assertEqual(sorted(entry), sorted(i18n.LOCALE_NAMES),
                             f"{key} 的语言集合不一致")
            for locale, text in entry.items():
                self.assertTrue(str(text).strip(), f"{key} 的 {locale} 译文为空")

    def test_phase_texts_contain_no_hardcoded_total(self) -> None:
        """4 条阶段名译文里不得再写死 ``/4`` 之类的总数。

        这是本轮的核心收口：总数一变（加 D0）就要改 8 种语言，漏改一处就是
        永久错号。序号现在只由 ``dedup_phase_prefix`` 拼。
        """
        for key in ("dedup_phase_build", "dedup_phase_hash",
                    "dedup_phase_fingerprint", "dedup_phase_meta",
                    "dedup_phase_acoustid"):
            entry = i18n._TRANSLATIONS[key]
            for locale, text in entry.items():
                self.assertNotIn("/4", text, f"{key} 的 {locale} 仍写死总数：{text}")
                self.assertNotIn("/5", text, f"{key} 的 {locale} 仍写死总数：{text}")

    def test_prefix_template_has_all_placeholders(self) -> None:
        """``dedup_phase_prefix`` 必须带齐 ``{n}`` / ``{total}`` / ``{name}``。"""
        entry = i18n._TRANSLATIONS["dedup_phase_prefix"]
        for locale, text in entry.items():
            for placeholder in ("{n}", "{total}", "{name}"):
                self.assertIn(placeholder, text,
                              f"{locale} 缺少占位符 {placeholder}：{text}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
