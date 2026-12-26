"""启动期异常兜底（应用 + 安装程序）的纯标准库诊断通道用例。

覆盖两条 Fenster 链路在 ``--windowed`` 下的静默失败：
1. ``src/seqaudio/app.py``：导入期 / ``QApplication`` 创建期异常写
   ``data/logs/startup_error.log`` 并弹原生 ``MessageBoxW(..., 0x10)``；
2. ``installer/installer.py``：早期异常写 ``%TEMP%/seqaudio_setup_error.log``，
   且不吞掉 ``silent_install()`` 的正常退出码。

所有用例都 monkeypatch ``ctypes.windll.user32``，绝不真的弹窗阻塞测试进程。
"""

from __future__ import annotations

import ctypes
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PySide6.QtWidgets import QApplication  # noqa: E402

from seqaudio import app as app_entry  # noqa: E402


class _FakeUser32:
    """记录 ``MessageBoxW`` 调用的替身，验证 MB_ICONERROR 与文案。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def MessageBoxW(self, hwnd, text, title, flags):  # noqa: N802 - 对齐 Win32 API
        self.calls.append((hwnd, text, title, flags))
        return 1


def _load_installer_module():
    """按文件路径加载独立安装脚本（它不在 ``sys.path`` 里）。"""
    path = ROOT / "installer" / "installer.py"
    spec = importlib.util.spec_from_file_location("seqaudio_installer_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class AppStartupFallbackTest(unittest.TestCase):
    """应用入口启动兜底。"""

    def setUp(self) -> None:
        self._tmp = tempfile.mkdtemp(prefix="seq_startup_diag_")
        self.log_path = Path(self._tmp) / "startup_error.log"
        self.fake_user32 = _FakeUser32()

    def test_report_writes_traceback_and_shows_error_icon(self) -> None:
        """异常全文 + 版本/命令行/时间落盘，且 MessageBoxW 使用 0x10。"""
        try:
            raise RuntimeError("kaboom")
        except RuntimeError as exc:
            with (
                mock.patch.object(app_entry, "_startup_log_path", return_value=self.log_path),
                mock.patch.object(ctypes.windll, "user32", self.fake_user32),
            ):
                returned = app_entry._report_startup_failure(exc)
        self.assertEqual(returned, self.log_path)
        body = self.log_path.read_text(encoding="utf-8")
        for expected in (
            "Traceback (most recent call last)",
            "RuntimeError: kaboom",
            "版本:",
            "程序:",
            "命令行:",
            "时间:",
        ):
            self.assertIn(expected, body)
        self.assertEqual(len(self.fake_user32.calls), 1)
        hwnd, text, title, flags = self.fake_user32.calls[0]
        self.assertEqual(hwnd, 0)
        self.assertEqual(flags, 0x10)
        self.assertIn("启动失败", text)
        self.assertIn("RuntimeError: kaboom", text)
        self.assertIn(str(self.log_path), text)
        self.assertIn("启动失败", title)

    def test_main_outer_catch_reports_once_before_gui_hook(self) -> None:
        """GUI 钩子安装前逃出 main() 的异常：写启动日志 + 弹一次原生框，返回 1。"""
        with (
            mock.patch.object(app_entry, "_run_main", side_effect=RuntimeError("early boom")),
            mock.patch.object(app_entry, "_GUI_EXCEPTHOOK_INSTALLED", False),
            mock.patch.object(app_entry, "_startup_log_path", return_value=self.log_path),
            mock.patch.object(ctypes.windll, "user32", self.fake_user32),
        ):
            code = app_entry.main([])
        self.assertEqual(code, 1)
        self.assertIn("early boom", self.log_path.read_text(encoding="utf-8"))
        self.assertEqual(len(self.fake_user32.calls), 1)
        self.assertEqual(self.fake_user32.calls[0][3], 0x10)

    def test_main_outer_catch_defers_to_gui_hook_after_install(self) -> None:
        """GUI 钩子已安装时只重新抛出，不重复写 startup_error.log / 弹原生框。"""
        with (
            mock.patch.object(app_entry, "_run_main", side_effect=RuntimeError("late boom")),
            mock.patch.object(app_entry, "_GUI_EXCEPTHOOK_INSTALLED", True),
            mock.patch.object(app_entry, "_startup_log_path", return_value=self.log_path),
            mock.patch.object(ctypes.windll, "user32", self.fake_user32),
        ):
            with self.assertRaisesRegex(RuntimeError, "late boom"):
                app_entry.main([])
        self.assertFalse(self.log_path.exists())
        self.assertEqual(self.fake_user32.calls, [])

    def test_preflight_qt_platform_bad_plugin_raises_catchable_error(self) -> None:
        """非法 QT_QPA_PLATFORM 在 QApplication 之前变成可捕获的 RuntimeError。"""
        with mock.patch.dict(os.environ, {"QT_QPA_PLATFORM": "does_not_exist"}):
            with self.assertRaises(RuntimeError) as ctx:
                app_entry._preflight_qt_platform()
        self.assertIn("does_not_exist", str(ctx.exception))
        self.assertIn("Qt 平台插件不可用", str(ctx.exception))

    def test_controlled_qt_platform_failure_via_main(self) -> None:
        """等效受控复现 QT_QPA_PLATFORM=does_not_exist：落日志 + 原生框。"""
        with (
            mock.patch.dict(os.environ, {"QT_QPA_PLATFORM": "does_not_exist"}),
            mock.patch.object(QApplication, "instance", return_value=None),
            mock.patch.object(app_entry, "_acquire_single_instance", return_value=object()),
            mock.patch.object(app_entry, "_startup_log_path", return_value=self.log_path),
            mock.patch.object(ctypes.windll, "user32", self.fake_user32),
        ):
            code = app_entry.main([])
        self.assertEqual(code, 1)
        body = self.log_path.read_text(encoding="utf-8")
        self.assertIn("Qt 平台插件不可用", body)
        self.assertIn("QT_QPA_PLATFORM='does_not_exist'", body)
        self.assertIn("Traceback", body)
        self.assertEqual(len(self.fake_user32.calls), 1)
        self.assertEqual(self.fake_user32.calls[0][3], 0x10)

    def test_qt_platform_with_colon_options_is_accepted(self) -> None:
        """``offscreen:fontsmoothing=0`` 这类带冒号参数不得被拼成假 DLL 名。"""
        installer = _load_installer_module()
        with mock.patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen:fontsmoothing=0"}):
            app_entry._preflight_qt_platform()
            installer._preflight_qt_platform()
        with mock.patch.dict(os.environ, {"QT_QPA_PLATFORM": "does_not_exist:fontsmoothing=0"}):
            for preflight in (app_entry._preflight_qt_platform, installer._preflight_qt_platform):
                with self.assertRaises(RuntimeError) as ctx:
                    preflight()
                self.assertIn("qdoes_not_exist.dll", str(ctx.exception))
                self.assertNotIn("qdoes_not_exist:fontsmoothing=0.dll", str(ctx.exception))

    def test_startup_log_path_falls_back_on_system_exit(self) -> None:
        """写探针抛 SystemExit（如沙箱删除配额）也必须退回 TEMP，不盖掉原异常。"""
        with (
            mock.patch.object(Path, "unlink", side_effect=SystemExit(1)),
            mock.patch.object(app_entry.tempfile, "gettempdir", return_value=self._tmp),
        ):
            self.assertEqual(
                app_entry._startup_log_path(),
                Path(self._tmp) / "seqaudio_startup_error.log",
            )
        try:
            raise RuntimeError("real startup failure")
        except RuntimeError as exc:
            with (
                mock.patch.object(app_entry, "_startup_log_path", side_effect=SystemExit(1)),
                mock.patch.object(ctypes.windll, "user32", self.fake_user32),
            ):
                returned = app_entry._report_startup_failure(exc)
        self.assertIsNone(returned)
        self.assertEqual(len(self.fake_user32.calls), 1)
        self.assertEqual(self.fake_user32.calls[0][3], 0x10)

    def test_onedir_internal_plugin_dir_is_candidate(self) -> None:
        """PyInstaller 6.x onedir 的 <exe_dir>/_internal/PySide6/plugins/platforms 在候选内。"""
        installer = _load_installer_module()
        fake_exe = Path(self._tmp) / "音序管家.exe"
        internal_plugins = fake_exe.parent / "_internal" / "PySide6" / "plugins" / "platforms"
        internal_plugins.mkdir(parents=True, exist_ok=True)
        plugin = internal_plugins / "qoffscreen.dll"
        plugin.write_bytes(b"fake plugin")
        with (
            mock.patch.object(sys, "executable", str(fake_exe)),
            mock.patch.dict(sys.modules, {"PySide6": None}),
            mock.patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen:fontsmoothing=0"}),
        ):
            self.assertIn(internal_plugins, app_entry._platform_plugin_dirs())
            app_entry._preflight_qt_platform()
            installer._preflight_qt_platform()
            plugin.unlink()
            for preflight in (app_entry._preflight_qt_platform, installer._preflight_qt_platform):
                with self.assertRaises(RuntimeError) as ctx:
                    preflight()
                self.assertIn("_internal", str(ctx.exception))


class InstallerStartupFallbackTest(unittest.TestCase):
    """安装程序入口兜底。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.installer = _load_installer_module()

    def setUp(self) -> None:
        self._tmp = tempfile.mkdtemp(prefix="seq_setup_diag_")
        self.log_path = Path(self._tmp) / self.installer._SETUP_ERROR_LOG
        self.fake_user32 = _FakeUser32()

    def test_report_writes_temp_log_and_shows_error_icon(self) -> None:
        """早期异常写 %TEMP%/seqaudio_setup_error.log 且弹 0x10 原生框。"""
        try:
            raise RuntimeError("setup boom")
        except RuntimeError as exc:
            with (
                mock.patch.object(self.installer.tempfile, "gettempdir", return_value=self._tmp),
                mock.patch.object(ctypes.windll, "user32", self.fake_user32),
            ):
                path = self.installer._report_setup_failure(exc)
        self.assertEqual(path, self.log_path)
        body = self.log_path.read_text(encoding="utf-8")
        self.assertIn("Traceback (most recent call last)", body)
        self.assertIn("RuntimeError: setup boom", body)
        self.assertEqual(len(self.fake_user32.calls), 1)
        self.assertEqual(self.fake_user32.calls[0][3], 0x10)
        self.assertIn("安装程序启动失败", self.fake_user32.calls[0][2])

    def test_main_catches_early_exception(self) -> None:
        """QApplication 之前的异常：返回 1、落盘、弹原生框。"""
        with (
            mock.patch.object(self.installer, "_run_main", side_effect=RuntimeError("QApp boom")),
            mock.patch.object(self.installer.tempfile, "gettempdir", return_value=self._tmp),
            mock.patch.object(ctypes.windll, "user32", self.fake_user32),
        ):
            code = self.installer.main()
        self.assertEqual(code, 1)
        self.assertIn("QApp boom", self.log_path.read_text(encoding="utf-8"))
        self.assertEqual(len(self.fake_user32.calls), 1)
        self.assertEqual(self.fake_user32.calls[0][3], 0x10)

    def test_normal_exit_codes_are_preserved(self) -> None:
        """silent_install 的正常返回码（0/2/3）原样透传，不写错误日志、不弹框。"""
        for code in (0, 2, 3):
            with (
                mock.patch.object(self.installer, "_run_main", return_value=code),
                mock.patch.object(self.installer.tempfile, "gettempdir", return_value=self._tmp),
                mock.patch.object(ctypes.windll, "user32", self.fake_user32),
            ):
                self.assertEqual(self.installer.main(), code)
        self.assertFalse(self.log_path.exists())
        self.assertEqual(self.fake_user32.calls, [])

    def test_installer_preflight_bad_plugin(self) -> None:
        """Setup.exe 同样在 QApplication 之前把非法平台插件变成可捕获异常。"""
        with mock.patch.dict(os.environ, {"QT_QPA_PLATFORM": "does_not_exist"}):
            with self.assertRaisesRegex(RuntimeError, "Qt 平台插件不可用"):
                self.installer._preflight_qt_platform()


if __name__ == "__main__":
    unittest.main(verbosity=2)
