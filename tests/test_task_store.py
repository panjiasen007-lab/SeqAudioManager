"""任务存档层（P0-3 断点续处理的数据基座）用例。

覆盖三件事：
1. **持久化健壮性**：原子写不留残渣、损坏/缺字段的存档不炸、删除可区分
   「本来就没有」与「删成功」。
2. **按 path 匹配**：两次运行之间用户增删曲目后，状态绝不能贴到别的歌上
   —— 这是最容易写成下标匹配、且出错后用户完全看不出来的地方。
3. **stale 判定**：源文件被改动/删除就不可续跑；但 mtime 精度差异不能
   把「没改过」误判成「改过」，否则移动硬盘用户每次续跑都被要求重做。

运行：``python -m pytest tests/test_task_store.py -q``。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from seqaudio.core import task_store  # noqa: E402
from seqaudio.core.model import Track, TrackStatus  # noqa: E402
from seqaudio.core.task_store import (  # noqa: E402
    ITEM_DONE,
    ITEM_FAILED,
    ITEM_PENDING,
    ITEM_SKIPPED,
    ITEM_STALE,
    TaskItem,
    TaskRecord,
    TaskStore,
    apply_statuses,
    record_from_tracks,
    refresh_staleness,
    resumable_tracks,
)


class _TempDirCase(unittest.TestCase):
    """每个用例一个独立临时目录。

    为什么不用 ``paths.data_dir()``：那是用户真实的配置目录，测试往里写
    任务存档会污染开发机状态，还会与并行跑的其他用例互相踩。
    """

    def setUp(self) -> None:
        """准备临时根目录与指向它的 TaskStore。"""
        self._tmp = tempfile.mkdtemp(prefix="seq_task_")
        self.addCleanup(shutil.rmtree, self._tmp, True)
        self.root = Path(self._tmp)
        self.store = TaskStore(self.root)

    def make_file(self, name: str, content: str = "audio") -> Path:
        """在临时目录里造一个「音频文件」（内容无关，只关心 size/mtime）。"""
        target = self.root / name
        target.write_text(content, encoding="utf-8")
        return target

    def make_track(self, path: Path, status: TrackStatus = TrackStatus.PENDING) -> Track:
        """用给定路径造一个 Track；标签内容与本模块无关。"""
        return Track(path=path, status=status)


# ---------------------------------------------------------------- 持久化


class SaveLoadRoundTrip(_TempDirCase):
    """保存后原样读回：字段一个都不能丢，尤其嵌套的 params。"""

    def test_round_trip_keeps_every_field(self) -> None:
        record = TaskRecord(
            id="t1",
            kind="batch",
            created_at=100.5,
            updated_at=200.5,
            params={"threshold": 0.62, "do_rename": True, "nested": {"a": [1, 2]}},
            items=[
                TaskItem(path="C:/a.flac", mtime=11.0, size=100, status=ITEM_DONE,
                         note="已写标签"),
                TaskItem(path="C:/b.flac", mtime=12.0, size=200, status=ITEM_FAILED,
                         error="权限不足"),
            ],
        )
        self.store.save(record)
        loaded = self.store.load("t1")
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded.kind, "batch")
        self.assertEqual(loaded.created_at, 100.5)
        # params 是嵌套结构，必须能完整往返（JSON 化最容易在这里丢类型）
        self.assertEqual(loaded.params["threshold"], 0.62)
        self.assertEqual(loaded.params["nested"], {"a": [1, 2]})
        self.assertEqual(len(loaded.items), 2)
        self.assertEqual(loaded.items[0].path, "C:/a.flac")
        self.assertEqual(loaded.items[0].note, "已写标签")
        self.assertEqual(loaded.items[1].error, "权限不足")

    def test_save_updates_updated_at(self) -> None:
        """save 必须自动刷新 updated_at —— list_tasks 的排序全靠它。"""
        record = TaskRecord(id="t2", kind="scan", created_at=1.0, updated_at=1.0)
        before = time.time()
        self.store.save(record)
        self.assertGreaterEqual(record.updated_at, before)

    def test_atomic_write_leaves_no_tmp_file(self) -> None:
        """落盘后目录里不得残留 .json.tmp。

        残留的 tmp 说明原子写没走完/写法退化成直接覆写，那正是「断电留下
        半截 JSON」的来源。
        """
        self.store.save(TaskRecord(id="t3", kind="batch", created_at=1.0, updated_at=1.0))
        leftovers = [p.name for p in self.root.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [], f"残留临时文件：{leftovers}")


class LoadDegradation(_TempDirCase):
    """坏输入一律返回 None，绝不抛 —— 启动路径不能因为一个存档坏掉就打不开。"""

    def test_load_missing_id_returns_none(self) -> None:
        self.assertIsNone(self.store.load("does-not-exist"))

    def test_load_truncated_json_returns_none(self) -> None:
        """写到一半断电的典型形态：半个对象。"""
        target = self.store.path_for("broken")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('{"id": "broken", "kind": "batch", "items": [', encoding="utf-8")
        self.assertIsNone(self.store.load("broken"))

    def test_load_missing_required_fields_returns_none(self) -> None:
        """缺 id/kind 的 JSON 是合法 JSON，但不是合法存档。"""
        target = self.store.path_for("nofields")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"created_at": 1.0}), encoding="utf-8")
        self.assertIsNone(self.store.load("nofields"))

    def test_load_drops_broken_items_but_keeps_task(self) -> None:
        """单项坏掉只丢那一项：整份作废对用户损失太大。"""
        target = self.store.path_for("mixed")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps({
                "id": "mixed", "kind": "batch", "created_at": 1.0, "updated_at": 1.0,
                "params": {}, "items": [
                    {"path": "C:/ok.flac", "mtime": 1.0, "size": 10},
                    {"mtime": 2.0, "size": 20},          # 缺 path
                    "not-a-dict",                         # 类型就不对
                ],
            }),
            encoding="utf-8",
        )
        loaded = self.store.load("mixed")
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(len(loaded.items), 1)
        self.assertEqual(loaded.items[0].path, "C:/ok.flac")


class ListAndDelete(_TempDirCase):
    """列表排序与删除的语义。"""

    def test_list_orders_by_updated_at_desc(self) -> None:
        """最近的排最前：界面默认展示的就是「继续上次的任务」。"""
        for task_id, stamp in (("old", 10.0), ("new", 30.0), ("mid", 20.0)):
            record = TaskRecord(id=task_id, kind="batch",
                                created_at=stamp, updated_at=stamp)
            # 绕开 save 自动刷新 updated_at，直接写文件以固定排序依据
            record.updated_at = stamp
            target = self.store.path_for(task_id)
            self.root.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(record.to_dict()), encoding="utf-8")
        ordered = [item.id for item in self.store.list_tasks()]
        self.assertEqual(ordered, ["new", "mid", "old"])

    def test_list_skips_broken_files(self) -> None:
        """一个坏存档不该让整份任务列表变成错误页。"""
        self.store.save(TaskRecord(id="good", kind="batch", created_at=1.0, updated_at=1.0))
        broken = self.store.path_for("bad")
        broken.write_text("{ oops", encoding="utf-8")
        ids = [item.id for item in self.store.list_tasks()]
        self.assertIn("good", ids)
        self.assertNotIn("bad", ids)

    def test_list_on_missing_root_returns_empty(self) -> None:
        """从没存过任务时目录不存在，列表要是空表而不是抛异常。"""
        empty = TaskStore(self.root / "never-created")
        self.assertEqual(empty.list_tasks(), [])

    def test_delete_then_load_returns_none(self) -> None:
        self.store.save(TaskRecord(id="t9", kind="batch", created_at=1.0, updated_at=1.0))
        self.assertTrue(self.store.delete("t9"))
        self.assertIsNone(self.store.load("t9"))

    def test_delete_missing_returns_false(self) -> None:
        """「本来就没有」与「删成功」必须能区分，否则界面会误报「已删除」。"""
        self.assertFalse(self.store.delete("never-existed"))

    def test_unfinished_only_lists_tasks_with_pending_items(self) -> None:
        done = TaskRecord(id="finished", kind="batch", created_at=1.0, updated_at=1.0,
                          items=[TaskItem(path="C:/a", mtime=1.0, size=1, status=ITEM_DONE)])
        pending = TaskRecord(id="resumable", kind="batch", created_at=2.0, updated_at=2.0,
                             items=[TaskItem(path="C:/b", mtime=1.0, size=1,
                                             status=ITEM_FAILED)])
        self.store.save(done)
        self.store.save(pending)
        self.assertEqual([item.id for item in self.store.unfinished()], ["resumable"])


# ---------------------------------------------------------------- 建记录


class RecordFromTracks(_TempDirCase):
    """从曲目列表生成快照：path/mtime/size 必须一一对应真实文件。"""

    def test_items_mirror_track_files(self) -> None:
        first = self.make_file("one.flac", "AAAA")
        second = self.make_file("two.flac", "BB")
        record = record_from_tracks(
            [self.make_track(first), self.make_track(second)],
            kind="batch", params={"threshold": 0.7}, task_id="fixed",
        )
        self.assertEqual(record.id, "fixed")
        self.assertEqual(record.kind, "batch")
        self.assertEqual(record.params, {"threshold": 0.7})
        self.assertEqual([item.path for item in record.items],
                         [str(first), str(second)])
        self.assertEqual(record.items[0].size, 4)
        self.assertEqual(record.items[1].size, 2)
        self.assertAlmostEqual(record.items[0].mtime, first.stat().st_mtime, places=3)

    def test_generated_id_is_unique_within_same_second(self) -> None:
        """同一秒内建两个任务不能互相覆盖（时间戳相同靠随机后缀区分）。"""
        first = record_from_tracks([], kind="batch", params={})
        second = record_from_tracks([], kind="batch", params={})
        self.assertNotEqual(first.id, second.id)

    def test_missing_track_file_is_recorded_as_absent(self) -> None:
        """文件在扫描后、建快照前被删掉：不能崩，按「缺失」记下来。"""
        record = record_from_tracks(
            [self.make_track(self.root / "gone.flac")], kind="batch", params={})
        self.assertEqual(record.items[0].size, -1)
        self.assertLess(record.items[0].mtime, 0)


# ---------------------------------------------------------------- 回写状态


class ApplyStatuses(_TempDirCase):
    """回写必须按 path 匹配 —— 下标匹配是最隐蔽的错误。"""

    def test_maps_without_relying_on_index_order(self) -> None:
        """tracks 顺序与存档顺序相反时，状态仍要贴到正确的曲目上。"""
        first = self.make_file("a.flac")
        second = self.make_file("b.flac")
        record = TaskRecord(
            id="t", kind="batch", created_at=1.0, updated_at=1.0,
            items=[
                TaskItem(path=str(first), mtime=1.0, size=1, status=ITEM_DONE,
                         note="完成"),
                TaskItem(path=str(second), mtime=1.0, size=1, status=ITEM_FAILED,
                         error="写入失败"),
            ],
        )
        tracks = [self.make_track(second), self.make_track(first)]
        apply_statuses(record, tracks)
        self.assertEqual(tracks[0].status, TrackStatus.PENDING, "b 不该被贴成完成")
        self.assertIn("写入失败", tracks[0].notes)
        self.assertEqual(tracks[1].status, TrackStatus.DONE)
        self.assertIn("完成", tracks[1].notes)

    def test_ignores_items_absent_from_tracks(self) -> None:
        """存档里有、当前列表没有的项（文件被移走）静默忽略，不抛。"""
        record = TaskRecord(
            id="t", kind="batch", created_at=1.0, updated_at=1.0,
            items=[TaskItem(path="C:/vanished.flac", mtime=1.0, size=1,
                            status=ITEM_DONE)],
        )
        tracks = [self.make_track(self.make_file("kept.flac"))]
        apply_statuses(record, tracks)
        self.assertEqual(tracks[0].status, TrackStatus.PENDING)

    def test_stale_items_surface_as_needs_review(self) -> None:
        """stale 映射成「待人工确认」：源文件变了，结论需要人重新裁决。"""
        path = self.make_file("changed.flac")
        record = TaskRecord(
            id="t", kind="batch", created_at=1.0, updated_at=1.0,
            items=[TaskItem(path=str(path), mtime=1.0, size=1, status=ITEM_STALE)],
        )
        track = self.make_track(path)
        apply_statuses(record, [track])
        self.assertEqual(track.status, TrackStatus.NEEDS_REVIEW)


# ---------------------------------------------------------------- 续跑过滤


class ResumableTracks(_TempDirCase):
    """续跑分组：done/skipped/stale 跳过，pending/failed 重跑。"""

    def test_groups_by_item_status(self) -> None:
        paths = [self.make_file(f"{name}.flac")
                 for name in ("done", "failed", "skipped", "pending", "stale")]
        statuses = [ITEM_DONE, ITEM_FAILED, ITEM_SKIPPED, ITEM_PENDING, ITEM_STALE]
        record = TaskRecord(
            id="t", kind="batch", created_at=1.0, updated_at=1.0,
            items=[TaskItem(path=str(path), mtime=1.0, size=1, status=status)
                   for path, status in zip(paths, statuses)],
        )
        tracks = [self.make_track(path) for path in paths]
        to_run, to_skip = resumable_tracks(tracks, record)
        self.assertEqual([track.path for track in to_run],
                         [paths[1], paths[3]], "failed 与 pending 必须重跑")
        self.assertEqual([track.path for track in to_skip],
                         [paths[0], paths[2], paths[4]],
                         "done/skipped/stale 必须跳过（stale 重跑会覆盖用户改动）")

    def test_new_tracks_without_record_entry_are_run(self) -> None:
        """扫描后又加进来的新文件当然要处理。"""
        old = self.make_file("old.flac")
        fresh = self.make_file("fresh.flac")
        record = TaskRecord(
            id="t", kind="batch", created_at=1.0, updated_at=1.0,
            items=[TaskItem(path=str(old), mtime=1.0, size=1, status=ITEM_DONE)],
        )
        to_run, to_skip = resumable_tracks(
            [self.make_track(old), self.make_track(fresh)], record)
        self.assertEqual([track.path for track in to_run], [fresh])
        self.assertEqual([track.path for track in to_skip], [old])


# ---------------------------------------------------------------- stale 判定


class RefreshStaleness(_TempDirCase):
    """源文件变了就不可续跑；但精度差异不能误判。"""

    def test_mtime_change_marks_stale(self) -> None:
        path = self.make_file("m.flac")
        record = record_from_tracks([self.make_track(path)], kind="batch", params={})
        # 往前推 10 秒，模拟用户重新导出/编辑过这个文件
        os.utime(path, (time.time() - 10, time.time() - 10))
        self.assertEqual(refresh_staleness(record), 1)
        self.assertEqual(record.items[0].status, ITEM_STALE)

    def test_size_change_marks_stale(self) -> None:
        """大小变了即使 mtime 被刻意对齐也必须判 stale。"""
        path = self.make_file("s.flac", "short")
        record = record_from_tracks([self.make_track(path)], kind="batch", params={})
        original_mtime = path.stat().st_mtime
        path.write_text("a much longer content", encoding="utf-8")
        os.utime(path, (original_mtime, original_mtime))
        self.assertEqual(refresh_staleness(record), 1)
        self.assertEqual(record.items[0].status, ITEM_STALE)

    def test_deleted_file_marks_stale(self) -> None:
        """已删除的文件同样不可续跑（重跑只会换来一条 FAILED）。"""
        path = self.make_file("gone.flac")
        record = record_from_tracks([self.make_track(path)], kind="batch", params={})
        path.unlink()
        self.assertEqual(refresh_staleness(record), 1)
        self.assertEqual(record.items[0].status, ITEM_STALE)

    def test_small_mtime_drift_is_not_stale(self) -> None:
        """mtime 只差 0.5 秒不算改动 —— FAT32 的 2 秒精度就是靠这个容差兜住。"""
        path = self.make_file("drift.flac")
        record = record_from_tracks([self.make_track(path)], kind="batch", params={})
        base = record.items[0].mtime
        os.utime(path, (base + 0.5, base + 0.5))
        self.assertEqual(refresh_staleness(record), 0)
        self.assertEqual(record.items[0].status, ITEM_PENDING)

    def test_unchanged_file_stays_pending(self) -> None:
        """什么都没动过就必须保持原状态，否则续跑功能等于失效。"""
        path = self.make_file("same.flac")
        record = record_from_tracks([self.make_track(path)], kind="batch", params={})
        self.assertEqual(refresh_staleness(record), 0)
        self.assertEqual(record.items[0].status, ITEM_PENDING)

    def test_already_stale_not_counted_twice(self) -> None:
        """重复调用不能重复计数，否则界面提示的「有 N 项需确认」会虚高。"""
        path = self.make_file("st.flac")
        record = record_from_tracks([self.make_track(path)], kind="batch", params={})
        os.utime(path, (time.time() - 100, time.time() - 100))
        self.assertEqual(refresh_staleness(record), 1)
        self.assertEqual(refresh_staleness(record), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
