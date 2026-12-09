"""查重 D0 档（AcoustID 指纹判定同一录音）的用例。

**全部离线**：本文件不 import ``net.acoustid``、不碰 ``fpcalc``、不联网。
D0 走依赖注入 —— core 只接收「指纹查询已经做好的 ``{key: recording_id}``」，
所以这里用普通字典就能完整验证分派与合成逻辑。

覆盖三块：
1. ``group_d0``：分桶、单条不成组、未查过的不参与、空输入。
2. ``combine``：**向后兼容**（不传 d0_groups 时与旧行为一致）、D0 占位优先、
   D0 组默认勾选、组标签与排序。
3. ``find_dedup_groups``：注入 recording ids 后 D0 组出现在结果里；不注入时
   与旧行为一致；**取消分支也不能丢 D0 组**。
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from seqaudio.core import dedup  # noqa: E402
from seqaudio.core.dedup import (  # noqa: E402
    D0_CONF,
    TIER_D0,
    TIER_D1,
    TIER_ORDER,
    DedupItem,
    DedupOptions,
    combine,
    group_d0,
)
from seqaudio.core.model import AudioInfo, Tags, Track  # noqa: E402


def _track(path: Path, duration: float = 200.0) -> Track:
    """构造一条只填 D0 判定所需字段的 ``Track``（时长给个非零值）。"""
    return Track(
        path=path,
        info=AudioInfo(duration=duration),
        original=Tags(),
        working=Tags(),
    )


def _item(tmp: Path, name: str, size: int = 1000) -> DedupItem:
    """造一个比较节点；真的写文件，``DedupItem.size`` 靠 stat 取。"""
    path = tmp / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return DedupItem(key=str(path).lower(), track=_track(path))


class _TmpCase(unittest.TestCase):
    """每个用例一个独立临时目录（DedupItem.size 要真文件）。"""

    def setUp(self) -> None:
        """建临时目录。"""
        self._tmp = tempfile.TemporaryDirectory(prefix="seq_d0_")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)


# ---------------------------------------------------------------- 分组


class GroupD0(_TmpCase):
    """``group_d0`` 的分桶行为。"""

    def test_same_recording_forms_group_with_strong_tier(self) -> None:
        """同一 recording id 的两个文件 → 一组，tier=D0、confidence=D0_CONF。

        这是整个 D0 的立论：同一母带的 FLAC 与 MP3 字节不同、码率不同，
        但 recording id 一致 —— 字节哈希覆盖不到，而这正是用户要找的重复。
        """
        first = _item(self.root, "a.flac", size=100)
        second = _item(self.root, "a.mp3", size=50)
        groups = group_d0([first, second], {first.key: "rec-1", second.key: "rec-1"})
        self.assertEqual(len(groups), 1)
        self.assertEqual({item.key for item in groups[0]}, {first.key, second.key})
        for item in groups[0]:
            self.assertEqual(item.tier, TIER_D0)
            self.assertEqual(item.confidence, D0_CONF)
            self.assertIn("rec-1", item.evidence, "证据文案要带 recording id 供核查")

    def test_single_file_is_not_a_group(self) -> None:
        """只有 1 个文件的 recording id 不成组 —— 自己跟自己不算重复。"""
        only = _item(self.root, "only.flac")
        self.assertEqual(group_d0([only], {only.key: "rec-solo"}), [])

    def test_items_without_recording_id_are_skipped(self) -> None:
        """``recording_ids`` 里没有的项不参与任何组。

        「没查过」（D0 未启用）与「查不到」（库里没有）走同一条路：都不分组。
        这个区别对用户没有意义，只会增加解释成本。
        """
        known = _item(self.root, "known.flac")
        unknown = _item(self.root, "unknown.flac")
        groups = group_d0([known, unknown], {known.key: "rec-x"})
        self.assertEqual(groups, [], "只有一个已知项时不该成组")
        self.assertEqual(unknown.tier, "", "未查过的项不得被贴档位")

    def test_empty_mapping_returns_empty(self) -> None:
        """空字典 → 空列表（D0 未启用时的常态路径）。"""
        first = _item(self.root, "p.flac")
        second = _item(self.root, "q.flac")
        self.assertEqual(group_d0([first, second], {}), [])

    def test_different_recordings_stay_apart(self) -> None:
        """不同 recording id 不能合成一组 —— 那是两首不同的录音。"""
        first = _item(self.root, "r1.flac")
        second = _item(self.root, "r2.flac")
        self.assertEqual(
            group_d0([first, second], {first.key: "rec-A", second.key: "rec-B"}), [])


# ---------------------------------------------------------------- 合成


class CombineBackwardCompatibility(_TmpCase):
    """不传 ``d0_groups`` 时行为必须与引入 D0 之前完全一致。"""

    def test_combine_without_d0_matches_legacy_behaviour(self) -> None:
        """不传 d0_groups：组数、档位、勾选状态与旧行为一致。

        这条是安全底线。查重是 v1.8.2 已验收的功能，新增档位绝不能改变
        旧路径的结论，否则用户升级后看到的分组会和上一版不一样。
        """
        a = _item(self.root, "a.flac", size=100)
        b = _item(self.root, "a_copy.flac", size=100)
        for item in (a, b):
            item.tier = TIER_D1
            item.confidence = dedup.D1_CONF
        groups = combine([a, b], [[a, b]], [], [], [])
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0].tier, TIER_D1)
        self.assertTrue(groups[0].is_strong)
        # D1 非保留项默认勾选（旧行为）
        self.assertTrue(any(item.selected for item in groups[0].items))

    def test_d0_groups_defaults_to_none(self) -> None:
        """``d0_groups`` 必须是 keyword-only 且有默认值，既有调用方不用改。

        位置参数顺序一旦变动，所有既有调用点（含第三方脚本）都会静默错位。
        """
        with self.assertRaises(TypeError):
            combine([], [], [], [], [], DedupOptions(), [])


class CombineWithD0(_TmpCase):
    """D0 与其它档同时存在时的合成规则。"""

    def test_d0_takes_precedence_over_d1_overlap(self) -> None:
        """D0 与 D1 有重叠 → 同一节点不进两组，组标签取 D0。

        同一录音既有字节相同的副本、又有不同码率的另一版时，合成一组
        比拆成「D1 一组 + D0 另一组」更贴近用户认知：他要找的是「同一首」。
        """
        a = _item(self.root, "a.flac", size=100)
        b = _item(self.root, "a_copy.flac", size=100)
        c = _item(self.root, "a_128k.mp3", size=40)
        for item in (a, b):
            item.tier = TIER_D1
            item.confidence = dedup.D1_CONF
        c.tier = TIER_D0
        c.confidence = D0_CONF
        groups = combine([a, b, c], [[a, b]], [], [], [], d0_groups=[[a, b, c]])
        self.assertEqual(len(groups), 1, "重叠节点不得出现在两组里")
        self.assertEqual(groups[0].tier, TIER_D0, "组标签应取最强档 D0")
        self.assertEqual(len(groups[0].items), 3)
        self.assertEqual({item.key for item in groups[0].items},
                         {a.key, b.key, c.key}, "成员集合必须完整，不得丢任何一首")

    def test_d1_newcomer_merges_into_overlapping_d0_group(self) -> None:
        """D0 组与 D1 组**部分**重叠时，D1 的新成员必须并入 D0 组，不能丢。

        ``d0_groups=[[x, z]]``（不同码率同一录音）+ ``d1_groups=[[x, y]]``
        （x 与 y 字节相同）时，y 必须先被 D0 占位逻辑排除、再作为「新人」并入
        与它重叠的 D0 组，最终成为 ``{x, y, z}`` 一组。

        这是「宁多不漏」的落地：y 若因为 x 已被 D0 占用就被丢弃，用户会漏掉
        一份本该清理的副本 —— 而**漏删比误删更难被发现**（磁盘空间只是没省下来，
        不会有任何报错或提示）。

        断言必须检查**成员集合完整**，不能只断言组数或 tier：丢弃新人时组数与
        tier 都不变，只有成员少了 —— 那种残缺只有集合断言抓得住。
        """
        x = _item(self.root, "x.flac", size=100)
        y = _item(self.root, "y.flac", size=100)   # 与 x 字节相同 → D1 命中
        z = _item(self.root, "z.mp3", size=555)    # 不同码率同一录音 → 只进 D0
        d1_groups = dedup.group_d1([x, y])
        self.assertEqual([[item.key for item in members] for members in d1_groups],
                         [[x.key, y.key]], "前提：x 与 y 必须被 D1 判为同尺寸同哈希")
        for item in (x, z):
            item.tier = TIER_D0
            item.confidence = D0_CONF
        for item in (y,):
            item.tier = TIER_D1
            item.confidence = dedup.D1_CONF
        groups = combine([x, y, z], d1_groups, [], [], [],
                         d0_groups=[[x, z]])
        self.assertEqual(len(groups), 1, "应合成一组，而不是拆成 D0/D1 两组")
        self.assertEqual(groups[0].tier, TIER_D0)
        self.assertEqual({item.key for item in groups[0].items},
                         {x.key, y.key, z.key},
                         "D1 的新成员 y 被丢弃了：用户会漏删一份副本")

    def test_d0_group_items_default_selected(self) -> None:
        """D0 组的非保留项默认勾选（强证据，不该让用户逐组手点）。"""
        a = _item(self.root, "x.flac", size=500)
        b = _item(self.root, "x.mp3", size=200)
        for item in (a, b):
            item.tier = TIER_D0
            item.confidence = D0_CONF
        groups = combine([a, b], [], [], [], [], d0_groups=[[a, b]])
        self.assertEqual(len(groups), 1)
        self.assertEqual({item.key for item in groups[0].items}, {a.key, b.key})
        keeper = [item for item in groups[0].items if item.keep]
        self.assertEqual(len(keeper), 1, "必须恰好有一个保留项")
        losers = [item for item in groups[0].items if not item.keep]
        self.assertTrue(all(item.selected for item in losers),
                        "D0 组非保留项应默认勾选待删")

    def test_d0_group_sorts_before_d1(self) -> None:
        """D0 组排在最前（``TIER_ORDER`` 变了，排序要跟着正确）。"""
        d1a = _item(self.root, "d1a.flac", size=100)
        d1b = _item(self.root, "d1b.flac", size=100)
        for item in (d1a, d1b):
            item.tier = TIER_D1
            item.confidence = dedup.D1_CONF
        d0a = _item(self.root, "d0a.flac", size=10)
        d0b = _item(self.root, "d0b.mp3", size=5)
        for item in (d0a, d0b):
            item.tier = TIER_D0
            item.confidence = D0_CONF
        groups = combine([d1a, d1b, d0a, d0b], [[d1a, d1b]], [], [], [],
                         d0_groups=[[d0a, d0b]])
        self.assertEqual([group.tier for group in groups], [TIER_D0, TIER_D1])
        # 顺便钉住两组各自的成员：排序正确但成员串组（比如 D1 组里混进 D0 成员）
        # 同样是错的，只断言 tier 序列看不出来。
        self.assertEqual({item.key for item in groups[0].items}, {d0a.key, d0b.key})
        self.assertEqual({item.key for item in groups[1].items}, {d1a.key, d1b.key})

    def test_is_strong_includes_d0(self) -> None:
        """D0 组 ``is_strong`` 为 True（UI 据此决定默认勾选策略）。"""
        a = _item(self.root, "s1.flac", size=10)
        b = _item(self.root, "s2.flac", size=10)
        for item in (a, b):
            item.tier = TIER_D0
        groups = combine([a, b], [], [], [], [], d0_groups=[[a, b]])
        self.assertTrue(groups[0].is_strong)

    def test_tier_order_starts_with_d0(self) -> None:
        """``TIER_ORDER`` 首位是 D0 —— 强弱序是排序与标签的唯一真值来源。"""
        self.assertEqual(TIER_ORDER[0], TIER_D0)
        self.assertEqual(TIER_ORDER[0], "D0")


# ---------------------------------------------------------------- 主流程


class FindDedupGroupsWithD0(_TmpCase):
    """``find_dedup_groups`` 的 D0 注入路径与取消分支。"""

    def _tracks(self) -> tuple[list[Track], dict[str, str]]:
        """造两首「不同码率、同一录音」的曲目并给出 recording ids 映射。"""
        flac = self.root / "song.flac"
        mp3 = self.root / "song.mp3"
        flac.write_bytes(b"F" * 400)
        mp3.write_bytes(b"M" * 120)
        tracks = [_track(flac), _track(mp3)]
        recording_ids = {str(flac).lower(): "rec-42", str(mp3).lower(): "rec-42"}
        return tracks, recording_ids

    def test_d0_group_appears_when_ids_injected(self) -> None:
        """传 ``d0_recording_ids`` → 结果里出现 D0 组。

        这两首大小、格式都不同，D1 必然判定不出；D0 是唯一能抓到它们的手段。
        """
        tracks, recording_ids = self._tracks()
        options = DedupOptions(ffmpeg=None)  # 禁掉 D2，让用例不依赖 ffmpeg
        result = dedup.find_dedup_groups(tracks, options=options,
                                         d0_recording_ids=recording_ids)
        self.assertTrue(result.groups, "D0 应产出一组")
        self.assertEqual(result.groups[0].tier, TIER_D0)
        self.assertEqual(len(result.groups[0].items), 2)

    def test_no_ids_means_legacy_behaviour(self) -> None:
        """不传 ``d0_recording_ids`` → 与旧行为一致（这里应无组）。"""
        tracks, _ = self._tracks()
        options = DedupOptions(ffmpeg=None)
        result = dedup.find_dedup_groups(tracks, options=options)
        self.assertEqual(result.groups, [], "两份大小/内容不同的文件不该成组")

    def test_cancel_after_build_keeps_d0_groups(self) -> None:
        """扫描一开始就取消，D0 组也必须留在结果里。

        为什么钉这条：取消分支有三处 ``combine`` 调用，漏传 ``d0_groups`` 会让
        用户「点了停止，已算出来的组凭空少一批」—— 取消不该惩罚用户。
        """
        tracks, recording_ids = self._tracks()
        options = DedupOptions(ffmpeg=None)
        result = dedup.find_dedup_groups(tracks, options=options,
                                         cancel=lambda: True,
                                         d0_recording_ids=recording_ids)
        self.assertTrue(result.cancelled, "应立即判定为已取消")
        self.assertEqual(len(result.groups), 1, "取消不得丢已算出的 D0 组")
        self.assertEqual(result.groups[0].tier, TIER_D0)

    def test_options_read_include_acoustid_from_settings(self) -> None:
        """``DedupOptions.from_settings`` 读 ``dedup_include_acoustid``，缺字段回退 False。

        旧配置文件没有这个字段，必须安全回落 —— 否则升级后查重会突然变慢。
        """
        class _Settings:
            """带 ``dedup_include_acoustid`` 的新版设置替身。"""

            dedup_include_acoustid = True

        self.assertTrue(DedupOptions.from_settings(_Settings()).include_acoustid)

        class _Legacy:
            """旧版设置替身：完全没有该字段，必须安全回退 False。"""

        self.assertFalse(DedupOptions.from_settings(_Legacy()).include_acoustid)


class NoNetworkDependency(unittest.TestCase):
    """跨层契约：dedup 不认识网络，也不认识 fpcalc。"""

    def test_dedup_does_not_import_acoustid(self) -> None:
        """``dedup.py`` 的 import 语句里不得出现 ``acoustid``。

        一旦 import，纯离线的去重单测就全得联网打桩，而且 AcoustID 服务抖动
        会连带影响 D1/D2 的可用性。D0 一律走依赖注入。
        """
        source = Path(dedup.__file__).read_text(encoding="utf-8")
        imports = [
            line.strip()
            for line in source.splitlines()
            if line.lstrip().startswith(("import ", "from "))
        ]
        offenders = [line for line in imports if "acoustid" in line.lower()]
        self.assertEqual(offenders, [], f"违规 import：{offenders}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
