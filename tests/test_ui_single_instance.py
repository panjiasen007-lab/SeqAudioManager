"""单实例 WAKE 唤起托盘窗口的端到端用例。

真实起第一个实例的 43157 监听 socket + 主线程 ``_WakeRelay`` + 真 ``MainWindow``
（模拟 ``_hide_to_tray`` 收缩到托盘），再让第二个实例走 ``main([])`` 的拿不到锁
分支：必须发 ``WAKE``、静默退出 0，且第一个实例主窗口 ``isVisible() == True``。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtCore import QEvent, QThread  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from seqaudio import app as app_entry  # noqa: E402
from seqaudio.core.config import Settings  # noqa: E402
from seqaudio.core.task_store import TaskStore  # noqa: E402
from seqaudio.ui.main_window import MainWindow  # noqa: E402


def _pump(seconds: float = 3.0) -> None:
    """驱动 Qt 主线程事件队列，让排队的唤醒回调真正执行。"""
    app = QApplication.instance()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if app is not None:
            app.processEvents()
        time.sleep(0.02)


class SingleInstanceWakeTest(unittest.TestCase):
    """唤起路径 + 失败回退路径 + 线程亲和性。"""

    @classmethod
    def setUpClass(cls) -> None:
        instance = QApplication.instance()
        cls.app = instance if instance is not None else QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.mkdtemp(prefix="seq_wake_")
        self.addCleanup(shutil.rmtree, self._tmp, True)

        store_factory = mock.patch(
            "seqaudio.ui.main_window.TaskStore",
            side_effect=lambda *args, **kwargs: TaskStore(Path(self._tmp) / "tasks"),
        )
        store_factory.start()
        self.addCleanup(store_factory.stop)

        writable = mock.patch("seqaudio.core.paths._writable", return_value=True)
        writable.start()
        self.addCleanup(writable.stop)

        theme = mock.patch.object(MainWindow, "apply_theme", autospec=True)
        theme.start()
        self.addCleanup(theme.stop)

        settings = Settings(
            min_duration_sec=0,
            offline_mode=True,
            online_enabled=False,
            backup_enabled=False,
            ui_close_action="quit",
        )
        self.window = MainWindow(settings)
        self.window.show()
        self.window._hide_to_tray()
        self.app.processEvents()
        self.assertFalse(self.window.isVisible(), "前置条件：主窗口已收缩到托盘")

        self.sock = app_entry._acquire_single_instance()
        if self.sock is None:
            self.skipTest("单实例端口 43157 已被占用，跳过真实 socket 用例")
        self.relay = app_entry._WakeRelay()
        self.relay.woken.connect(self.window.restore_from_tray)
        app_entry._start_single_instance_listener(self.sock, self.relay.request)

    def tearDown(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass
        try:
            self.window.player_bridge.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.window.detach_global_event_filter()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.window.hide()
            self.window.deleteLater()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)
            self.app.processEvents()
        except Exception:  # noqa: BLE001
            pass
        self.window = None

    def test_second_instance_wakes_tray_hidden_window(self) -> None:
        """第二个实例拿不到锁 → 发 WAKE → 退出 0，第一个实例主窗口恢复可见。"""
        with (
            mock.patch.object(app_entry, "_acquire_single_instance", return_value=None),
            mock.patch.object(QMessageBox, "information") as info_box,
        ):
            code = app_entry.main([])

        self.assertEqual(code, 0)
        info_box.assert_not_called()
        deadline = time.monotonic() + 3.0
        while not self.window.isVisible() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.02)
        self.assertTrue(self.window.isVisible(), "WAKE 后第一个实例主窗口应恢复可见")

    def test_second_instance_falls_back_to_messagebox_when_wake_fails(self) -> None:
        """WAKE 失败（如端口被无关进程占用）才退回原有「已在运行」提示框。"""
        with (
            mock.patch.object(app_entry, "_acquire_single_instance", return_value=None),
            mock.patch.object(app_entry, "_wake_existing_instance", return_value=False),
            mock.patch.object(QMessageBox, "information", return_value=QMessageBox.Ok) as info_box,
        ):
            code = app_entry.main([])
        self.assertEqual(code, 0)
        info_box.assert_called_once()
        self.assertIn("音序管家已经在运行了", info_box.call_args.args[2])

    def test_wake_relay_runs_on_main_thread(self) -> None:
        """后台线程投递 WAKE，槽函数必须在 Qt 主线程执行（QWidget 线程安全）。"""
        main_thread = QThread.currentThread()
        seen: list[QThread] = []
        relay = app_entry._WakeRelay()
        relay.woken.connect(lambda: seen.append(QThread.currentThread()))

        worker = threading.Thread(target=relay.request, daemon=True)
        worker.start()
        worker.join(timeout=2.0)
        self.assertFalse(worker.is_alive())

        deadline = time.monotonic() + 3.0
        while not seen and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.02)
        self.assertEqual(len(seen), 1)
        self.assertIs(seen[0], main_thread)


if __name__ == "__main__":
    unittest.main(verbosity=2)
