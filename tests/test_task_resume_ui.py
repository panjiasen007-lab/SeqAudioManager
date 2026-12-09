"""启动续跑入口（P0-3 第④条）的界面用例。

为什么单独一个文件而不是塞进 test_task_store.py：那个文件验的是**存档层**
的纯数据/IO 行为，不碰 Qt；这里验的是「启动时怎么征询用户 + 怎么把结果交给
扫描线程」，必须建真窗口。混在一起会让 core 层的用例也背上 Qt 依赖。

覆盖 4 个启动分支：
1. 没有未完成任务 → 绝对安静（不弹窗、不发扫描）
2. 有任务且有 pending/failed → 询问后只把待跑项交给扫描线程
3. 有任务但已全部完成 → 提示「没有可继续的文件」，不扫描
4. 源文件被删除 → 该路径不进扫描列表

关键隔离点：``MainWindow.__init__`` 内部会 ``TaskStore()`` 到真实
``data/tasks/``，用例必须把 ``seqaudio.ui.main_window.TaskStore`` 换成指
临时目录的替身，否则会读写用户的真实任务存档。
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

from PySide6.QtCore import QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from seqaudio.core.config import Settings  # noqa: E402
from seqaudio.core.task_store import (  # noqa: E402
    ITEM_DONE,
    ITEM_FAILED,
    ITEM_PENDING,
    TaskItem,
    TaskRecord,
    TaskStore,
    record_from_tracks,
)
from seqaudio.core.model import Track  # noqa: E402
from seqaudio.ui import i18n  # noqa: E402
from seqaudio.ui.main_window import MainWindow  # noqa: E402


def _make_track_file(directory: Path, name: str) -> Path:
    """造一个占位的「音频文件」：本文件只验调度，不解码。

    用真实存在的空文件而不是虚构路径：``resume_unfinished_task`` 里有一次
    ``Path(...).exists()`` 过滤，虚构路径会被它拦掉，测不出真实行为。
    """
    target = directory / name
    target.write_bytes(b"placeholder")
    return target


class ResumeTaskTestBase(unittest.TestCase):
    """建一个真 ``MainWindow``，但把 ``TaskStore`` 指到临时目录。

    为什么不复用 ``test_ui_modes_independent.BaseWindowTest``：那个基类会合成
    真实音频、起播放引擎，用来验续跑弹窗纯属浪费；而它的 ``pump`` 逻辑与本文件
    无关。这里只保留必要的两件事 —— 窗口 + 隔离的数据目录。
    """

    @classmethod
    def setUpClass(cls) -> None:
        """建 QApplication；本文件不需要音频素材。"""
        instance = QApplication.instance()
        cls.app = instance if instance is not None else QApplication([])

    def setUp(self) -> None:
        """准备临时任务目录、替身 TaskStore 与主窗口。"""
        self._tmp = tempfile.mkdtemp(prefix="seq_resume_")
        self.addCleanup(shutil.rmtree, self._tmp, True)
        self.root = Path(self._tmp)
        self.tasks_root = self.root / "tasks"
        self.audio_dir = self.root / "audio"
        self.audio_dir.mkdir(parents=True, exist_ok=True)

        # 为什么用 side_effect 而不是 return_value：每次 TaskStore() 都应该拿到
        # 同一个 root，但不同实例（本地被调用的、被测代码里的）各自新建也行 ——
        # 用工厂保证它们全指向同一个临时目录，而不是同一个对象。
        store_factory = mock.patch(
            "seqaudio.ui.main_window.TaskStore",
            side_effect=lambda *args, **kwargs: TaskStore(self.tasks_root),
        )
        store_factory.start()
        self.addCleanup(store_factory.stop)

        # 主窗口构造时会做一次可写探测（写探针文件再删），本机沙箱有删除配额，
        # 全量跑时会被前面的用例吃满 → 构造处直接 SystemExit。统一短路掉。
        writable = mock.patch("seqaudio.core.paths._writable", return_value=True)
        writable.start()
        self.addCleanup(writable.stop)

        # 本机已知问题：反复构造窗口时 apply_theme → setStyleSheet 会卡；
        # 与本次要验的续跑调度无关，构造期跳过。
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
        # 扫描会真的起线程去解析文件，本文件只验「交给扫描线程的路径对不对」，
        # 所以把入口换成记录器 —— 顺带避免离屏环境下的线程收尾问题。
        self.scanned: list[list[Path]] = []
        self.window._start_scan = lambda paths: self.scanned.append(list(paths))

    def tearDown(self) -> None:
        """按 M1 修好的顺序收尾，避免窗口累积把后续文件拖挂。"""
        try:
            self.window.player_bridge.shutdown()
        except Exception:  # noqa: BLE001 - 收尾失败不该让用例结果变红
            pass
        # 先摘应用级过滤器再销毁：QApplication 持有强引用，不摘的话窗口销毁后
        # 过滤器仍会收到事件并访问已释放的表格视口 → 段错误。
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

    def save_task(self, items: list[TaskItem], task_id: str = "task-1",
                  kind: str = "batch", updated_at: float = 0.0) -> TaskRecord:
        """把一个手写任务写进临时存档目录，返回记录本体。"""
        record = TaskRecord(
            id=task_id,
            kind=kind,
            created_at=1.0,
            updated_at=updated_at or 1.0,
            params={"threshold": 0.62},
            items=items,
        )
        TaskStore(self.tasks_root).save(record)
        return record

    def item_for(self, path: Path, status: str = ITEM_PENDING) -> TaskItem:
        """按真实文件的当前 mtime/size 造一项，status 可指定。"""
        stat = path.stat()
        return TaskItem(path=str(path), mtime=stat.st_mtime,
                        size=stat.st_size, status=status)


class NoUnfinishedTask(ResumeTaskTestBase):
    """最常见路径：没有待续跑任务时必须绝对安静。"""

    def test_no_record_returns_silently(self) -> None:
        """没有存档 → 不弹窗、不扫描，``_resume_record`` 保持 None。

        为什么连日志都不许写：每次开软件都弹/写一条「没有未完成任务」，
        等于制造噪声，用户会以为软件在报错。
        """
        with mock.patch.object(QMessageBox, "information") as info, \
                mock.patch.object(self.window, "_confirm_resume") as confirm:
            self.window.resume_unfinished_task()
        info.assert_not_called()
        confirm.assert_not_called()
        self.assertEqual(self.scanned, [], "无任务时不得启动扫描")
        self.assertIsNone(self.window._resume_record)

    def test_finished_task_is_not_offered(self) -> None:
        """全部 done 的任务不算「未完成」，不该被提示续跑。

        ``unfinished()`` 依据 ``has_pending``，这里从 UI 侧再钉一遍：
        判定写错会让用户每次启动都被一个早已做完的任务骚扰。
        """
        path = _make_track_file(self.audio_dir, "done.flac")
        self.save_task([self.item_for(path, ITEM_DONE)])
        with mock.patch.object(QMessageBox, "information") as info:
            self.window.resume_unfinished_task()
        info.assert_not_called()
        self.assertEqual(self.scanned, [])


class ResumeOnlyPendingItems(ResumeTaskTestBase):
    """核心分支：同意续跑后，只有 pending/failed 项进扫描列表。"""

    def test_continue_scans_only_unfinished_items(self) -> None:
        """done 项绝不重跑，pending/failed 项才进扫描列表。

        这是「已完成项不重做」的产品要求落到 UI 的最后一环，判定写在存档层，
        但真正决定「哪些文件被送给扫描线程」的是这里。
        """
        done = _make_track_file(self.audio_dir, "done.flac")
        pending = _make_track_file(self.audio_dir, "pending.flac")
        failed = _make_track_file(self.audio_dir, "failed.flac")
        self.save_task([
            self.item_for(done, ITEM_DONE),
            self.item_for(pending, ITEM_PENDING),
            self.item_for(failed, ITEM_FAILED),
        ])
        with mock.patch.object(self.window, "_confirm_resume", return_value=True) as confirm:
            self.window.resume_unfinished_task()
        confirm.assert_called_once_with(2)
        self.assertEqual(len(self.scanned), 1)
        self.assertEqual(
            sorted(path.name for path in self.scanned[0]),
            ["failed.flac", "pending.flac"],
            "只应扫描 pending/failed 两项，done 不得重跑",
        )
        self.assertIsNotNone(self.window._resume_record, "同意续跑后必须记下任务")

    def test_later_does_not_scan_and_keeps_no_record(self) -> None:
        """用户选「稍后」→ 不扫描、不记任务，下次启动还能再问一次。"""
        path = _make_track_file(self.audio_dir, "later.flac")
        self.save_task([self.item_for(path, ITEM_PENDING)])
        with mock.patch.object(self.window, "_confirm_resume", return_value=False):
            self.window.resume_unfinished_task()
        self.assertEqual(self.scanned, [])
        self.assertIsNone(self.window._resume_record)

    def test_only_latest_task_is_offered(self) -> None:
        """多个未完成任务只问最近那个 —— 连环对话框会让用户乱点。"""
        newer = _make_track_file(self.audio_dir, "newer.flac")
        older = _make_track_file(self.audio_dir, "older.flac")
        self.save_task([self.item_for(older, ITEM_PENDING)],
                       task_id="old", updated_at=10.0)
        self.save_task([self.item_for(newer, ITEM_PENDING)],
                       task_id="new", updated_at=99.0)
        with mock.patch.object(self.window, "_confirm_resume", return_value=True):
            self.window.resume_unfinished_task()
        self.assertIsNotNone(self.window._resume_record)
        assert self.window._resume_record is not None
        self.assertEqual(self.window._resume_record.id, "new")
        self.assertEqual([path.name for path in self.scanned[0]], ["newer.flac"])


class ResumeEmptyBranches(ResumeTaskTestBase):
    """没有可续跑项时的两条路径：全部完成 / 源文件已失效。"""

    def test_all_items_finished_shows_information_only(self) -> None:
        """有任务但无 pending/failed → 只提示「没有可继续的文件」，不扫描。

        这里的任务必须**存在** pending 才进得来（否则 ``unfinished()`` 就滤掉
        了），所以用「一项 pending 但文件已被删」来构造 —— 这正是分支现场。
        """
        missing = self.audio_dir / "vanished.flac"
        # 先记下 size/mtime，再把文件删掉：存档里仍是 pending，但磁盘上没了
        missing.write_bytes(b"placeholder")
        item = self.item_for(missing, ITEM_PENDING)
        missing.unlink()
        self.save_task([item])
        with mock.patch.object(QMessageBox, "information") as info, \
                mock.patch.object(self.window, "_confirm_resume") as confirm:
            self.window.resume_unfinished_task()
        info.assert_called_once()
        confirm.assert_not_called()
        self.assertEqual(self.scanned, [], "无可续跑项时不得启动扫描")
        self.assertIsNone(self.window._resume_record)

    def test_deleted_source_is_excluded_from_scan(self) -> None:
        """被删除的源文件不进扫描列表，其余 pending 项照常续跑。

        这是第 4 条验收：``refresh_staleness`` 标 stale 之后还要按实际存在性
        再过滤一次，否则 ScanWorker 会为每个不存在的路径各产一条错误行。
        """
        alive = _make_track_file(self.audio_dir, "alive.flac")
        gone = self.audio_dir / "gone.flac"
        gone.write_bytes(b"placeholder")
        gone_item = self.item_for(gone, ITEM_PENDING)
        gone.unlink()
        self.save_task([self.item_for(alive, ITEM_PENDING), gone_item])
        with mock.patch.object(self.window, "_confirm_resume", return_value=True):
            self.window.resume_unfinished_task()
        self.assertEqual(len(self.scanned), 1)
        self.assertEqual([path.name for path in self.scanned[0]], ["alive.flac"],
                         "已删除的源文件不得进入扫描列表")

    def test_modified_source_is_treated_as_stale_and_skipped(self) -> None:
        """源文件被改动 → 标 stale → 不进扫描列表（跳过而非重算）。

        为什么跳过：重算会在用户不知情的情况下覆盖他刚改过的文件。
        """
        changed = _make_track_file(self.audio_dir, "changed.flac")
        item = self.item_for(changed, ITEM_PENDING)
        self.save_task([item])
        # 往未来推 10 秒，超出 1 秒容差，模拟用户重新导出/编辑过
        fresh = changed.stat().st_mtime + 10
        os.utime(changed, (fresh, fresh))
        with mock.patch.object(QMessageBox, "information") as info, \
                mock.patch.object(self.window, "_confirm_resume") as confirm:
            self.window.resume_unfinished_task()
        info.assert_called_once()
        confirm.assert_not_called()
        self.assertEqual(self.scanned, [])

    def test_stale_marks_are_persisted_so_next_launch_is_quiet(self) -> None:
        """stale 判定必须落盘，否则「没有可继续的文件」每次开机弹一遍。

        为什么不落盘就会重复弹：下一次启动从磁盘重新载入存档，那些项还是
        pending，于是又进同一个分支 —— 用户会以为软件坏了。
        """
        changed = _make_track_file(self.audio_dir, "changed2.flac")
        self.save_task([self.item_for(changed, ITEM_PENDING)])
        fresh = changed.stat().st_mtime + 10
        os.utime(changed, (fresh, fresh))

        with mock.patch.object(QMessageBox, "information") as first_info:
            self.window.resume_unfinished_task()
        first_info.assert_called_once()

        # 第二次调用的现场完全一致，但磁盘上状态已刷新 → 不该再提示
        with mock.patch.object(QMessageBox, "information") as second_info, \
                mock.patch.object(self.window, "_confirm_resume") as confirm:
            self.window.resume_unfinished_task()
        second_info.assert_not_called()
        confirm.assert_not_called()
        self.assertEqual(self.scanned, [])


class ScanFinishedAppliesStatuses(ResumeTaskTestBase):
    """扫描完成回调必须把任务状态回写到曲目上。"""

    def test_scan_finished_applies_record_statuses(self) -> None:
        """``_on_scan_finished`` 要把 done/failed 贴回对应曲目。

        这是续跑链路的收口：用户看到的第一屏列表就该带着上次的处理结果，
        否则「续跑」看起来像从零开始。
        """
        done = _make_track_file(self.audio_dir, "done.flac")
        pending = _make_track_file(self.audio_dir, "pending.flac")
        record = self.save_task([
            self.item_for(done, ITEM_DONE),
            self.item_for(pending, ITEM_PENDING),
        ])
        self.window._resume_record = record
        tracks = [Track(path=done), Track(path=pending)]
        self.window._on_scan_finished(tracks)
        from seqaudio.core.model import TrackStatus

        self.assertEqual(tracks[0].status, TrackStatus.DONE, "done 项应恢复为完成")
        self.assertEqual(tracks[1].status, TrackStatus.PENDING, "pending 项保持待处理")
        self.assertIsNone(self.window._resume_record, "应用后必须清空，避免二次套用")

    def test_empty_scan_keeps_record_for_next_time(self) -> None:
        """扫描空结果提前返回时**不得**消费掉任务记录。

        为什么钉这条：``_on_scan_finished`` 的空结果分支在原实现里提前 return，
        若把状态回写放在它之前，任务会在没有任何曲目的情况下被丢掉 ——
        用户下次启动就再也看不到「继续」提示了。
        """
        record = self.save_task([
            TaskItem(path=str(self.audio_dir / "never.flac"), mtime=1.0, size=1,
                     status=ITEM_PENDING),
        ])
        self.window._resume_record = record
        self.window._on_scan_finished([])
        self.assertIs(self.window._resume_record, record,
                      "空扫描不得消费任务记录")


class ResumeTextsCoverAllLocales(unittest.TestCase):
    """5 个新词条必须在 8 语言里全部有值 —— 漏一种就静默回落中文。"""

    KEYS = (
        "task_resume_title",
        "task_resume_text",
        "task_resume_continue",
        "task_resume_later",
        "task_resume_empty",
    )

    def test_every_locale_has_text(self) -> None:
        """逐语言逐键断言非空，并检查没有多余语言码。"""
        for key in self.KEYS:
            entry = i18n._TRANSLATIONS.get(key)
            self.assertIsNotNone(entry, f"缺词条 {key}")
            assert entry is not None
            self.assertEqual(sorted(entry), sorted(i18n.LOCALE_NAMES),
                             f"{key} 的语言集合与 LOCALE_NAMES 不一致")
            for locale, text in entry.items():
                self.assertTrue(str(text).strip(), f"{key} 的 {locale} 译文为空")

    def test_placeholder_renders_in_every_locale(self) -> None:
        """``{n}`` 占位在 8 语言里都要真的被替换掉。

        漏掉占位符的语言会把 ``{n}`` 原样显示给用户，属于一眼可见的破窗。
        """
        original = i18n.current()
        try:
            for locale in i18n.LOCALE_NAMES:
                i18n.set_locale(locale)
                with self.subTest(locale=locale):
                    text = i18n.tr_format("task_resume_text", n=7)
                    self.assertIn("7", text, f"{locale} 未替换占位符：{text}")
                    self.assertNotIn("{n}", text, f"{locale} 残留占位符：{text}")
        finally:
            i18n.set_locale(original)


if __name__ == "__main__":
    unittest.main(verbosity=2)
