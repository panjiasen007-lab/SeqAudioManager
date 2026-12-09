"""数据源优先级（P1-1）的顺序解析与顺序驱动。

**全部离线**：三个数据源函数都靠 patch 掉 ``netmusic`` / ``qqmusic`` /
``musicbrainz`` / ``itunes`` / ``lrclib`` 的入口来断言**调用顺序**，不联网。

核心保护目标有两条：
1. **默认行为一字不变** —— 不传 ``order`` 时必须与改造前逐项一致。这是
   v1.8.x 已验收的匹配行为，大量用户依赖「中文歌优先国内源」。
2. **顺序只管「先试谁」，不管「能不能用」** —— 只调了前两个源时，剩下的源
   必须仍在末尾被调用，否则「我只想调顺序」会变成「我顺手关掉了三个源」。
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

from seqaudio.core.model import MatchCandidate  # noqa: E402
from seqaudio.net import aggregator  # noqa: E402
from seqaudio.net.lrclib import LyricsResult  # noqa: E402

TITLE = "七里香"
ARTIST = "周杰伦"


class FakeClient:
    """占位 HttpClient：本文件所有源函数都被 patch，客户端不会被真正使用。"""

    def get_bytes(self, *args, **kwargs):
        """被 patch 掩盖时不会走到这里；显式抛错以防意外静默通过。"""
        raise AssertionError("测试环境不应发起真实网络请求")


def _candidate(source: str = "网易云", title: str = TITLE) -> MatchCandidate:
    """造一条标题与查询吻合的候选（保证能过 accept 校验）。"""
    return MatchCandidate(source=source, title=title, artist=ARTIST, duration=200.0)


def _lyrics(source: str = "网易云") -> LyricsResult:
    """造一条歌词结果。"""
    return LyricsResult(synced="[00:01.00]歌词", plain="歌词", source=source)


# ---------------------------------------------------------------- parse_order


class ParseOrder(unittest.TestCase):
    """顺序串的解析规则 —— 五条规则各有对应用例，缺一条都可能静默改变行为。"""

    def test_empty_returns_default(self) -> None:
        """空串 / 纯空白 → 默认顺序（旧配置没有这个字段时的正常路径）。"""
        default = aggregator.DEFAULT_METADATA_ORDER
        for raw in ("", "   ", "\t\n"):
            with self.subTest(raw=raw):
                self.assertEqual(aggregator.parse_order(raw, default), default)

    def test_normal_string_keeps_given_order(self) -> None:
        """正常串 → 严格按串里的先后。"""
        got = aggregator.parse_order("itunes,qqmusic", aggregator.DEFAULT_METADATA_ORDER)
        self.assertEqual(got[:2], ("itunes", "qqmusic"))

    def test_unknown_keys_dropped(self) -> None:
        """未知键丢弃：源被重命名或删除后，旧配置里的键不该让流程炸掉。"""
        got = aggregator.parse_order(
            "gone,itunes,another", aggregator.DEFAULT_METADATA_ORDER)
        self.assertEqual(got[0], "itunes")
        self.assertNotIn("gone", got)
        self.assertNotIn("another", got)

    def test_duplicates_keep_first_only(self) -> None:
        """重复键只留第一次：同一源写两遍会让「上移」行为变得诡异。"""
        got = aggregator.parse_order(
            "itunes,netmusic,itunes", aggregator.DEFAULT_METADATA_ORDER)
        self.assertEqual(got.count("itunes"), 1)
        self.assertEqual(got[0], "itunes")

    def test_missing_sources_appended_to_tail(self) -> None:
        """**关键决策**：默认集合里有、串里没有的源要追加到末尾。

        用户只调了前两个源、配置里就只存这两个时，剩下的源不该凭空消失 ——
        否则「我只想调顺序」会变成「我顺手关掉了三个源」，那是最坏的意外后果。
        真正的禁用由 ``*_sources_disabled`` 表达，不该由顺序串兼职。
        """
        got = aggregator.parse_order("itunes,qqmusic", aggregator.DEFAULT_METADATA_ORDER)
        self.assertEqual(set(got), set(aggregator.DEFAULT_METADATA_ORDER),
                         "默认集合里的源一个都不能丢")
        self.assertEqual(got[-1], "musicbrainz", "未提及的源按默认顺序补在末尾")

    def test_case_and_spaces_tolerated(self) -> None:
        """大小写与空白容错：用户手改 config.json 时常带空格。"""
        got = aggregator.parse_order(" iTunes , netmusic ", aggregator.DEFAULT_METADATA_ORDER)
        self.assertEqual(got[0], "itunes")


# ---------------------------------------------------------------- 元数据


class SearchMetadataOrder(unittest.TestCase):
    """``search_metadata`` 的接力顺序。"""

    def _patch_all(self, calls: list[str], *, empty_first: bool = False):
        """让四个源都返回一条候选，并按调用顺序记录源名。"""
        def make(source: str):
            """生成一个返回该源候选的替身。"""
            def fake(*_args, **_kwargs):
                """记录调用并返回一条候选。"""
                calls.append(source)
                if empty_first and len(calls) == 1:
                    return []
                return [_candidate(source)]
            return fake

        return [
            mock.patch.object(aggregator.netmusic, "search", make("netmusic")),
            mock.patch.object(aggregator.qqmusic, "search", make("qqmusic")),
            mock.patch.object(aggregator.musicbrainz, "search_recordings", make("musicbrainz")),
            mock.patch.object(aggregator.itunes, "search", make("itunes")),
        ]

    def test_default_order_unchanged(self) -> None:
        """不传 order → 默认顺序 网易云 → QQ → MusicBrainz → iTunes，且首源即命中。

        第一个源就返回了能过校验的候选，所以后面三个都不该被调用 ——
        这与改造前一致（接力而非并集）。
        """
        calls: list[str] = []
        patches = self._patch_all(calls)
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        aggregator.search_metadata(FakeClient(), TITLE, ARTIST, "", duration=200.0)
        self.assertEqual(calls, ["netmusic"], "默认首源仍是网易云，命中即停")

    def test_custom_order_changes_sequence(self) -> None:
        """``order=(itunes, netmusic)`` → 先 itunes。

        让 itunes 返回空、netmusic 有结果，才能观察到「先试谁」而不只是
        「谁先命中」。
        """
        calls: list[str] = []
        patches = self._patch_all(calls, empty_first=True)
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        aggregator.search_metadata(
            FakeClient(), TITLE, ARTIST, "", duration=200.0,
            order=("itunes", "netmusic"))
        self.assertEqual(calls[:2], ["itunes", "netmusic"],
                         "用户调换顺序后必须先试 iTunes")

    def test_partial_order_keeps_other_sources(self) -> None:
        """``order`` 只写一个源 → 其余源仍在末尾被调用。

        这是「顺序 ≠ 禁用」的执行层保证：若实现按 order 只建一个 provider，
        用户「只调一个源」就等于静默关掉了其它三个。
        让所有源都返回空，逼它走完全部源，才能观察到完整顺序。
        """
        calls: list[str] = []

        def make(source: str):
            """让该源返回空结果并记录调用。"""
            def fake(*_args, **_kwargs):
                """记录调用并返回空列表。"""
                calls.append(source)
                return []
            return fake

        with mock.patch.object(aggregator.netmusic, "search", make("netmusic")), \
                mock.patch.object(aggregator.qqmusic, "search", make("qqmusic")), \
                mock.patch.object(aggregator.musicbrainz, "search_recordings",
                                  make("musicbrainz")), \
                mock.patch.object(aggregator.itunes, "search", make("itunes")):
            aggregator.search_metadata(
                FakeClient(), TITLE, ARTIST, "", duration=200.0, order=("itunes",))
        self.assertEqual(calls[:4],
                         ["itunes", "netmusic", "qqmusic", "musicbrainz"],
                         "第一轮：指定的源排最前，其余按默认顺序补在末尾")
        self.assertEqual(set(calls), {"netmusic", "qqmusic", "musicbrainz", "itunes"},
                         "其余三个源仍在末尾被调用，没有被静默关掉")
        # 全部返回空时会再走一轮「裸歌名放宽」，所以总数是 4 的倍数；
        # 断言这一点是为了确认放宽轮也没丢掉任何源。
        self.assertEqual(len(calls) % 4, 0, "每一轮都必须试满全部源")

    def test_use_flags_still_gate_sources(self) -> None:
        """``use_*=False`` 仍是总闸：order 里写了也不调。

        顺序与开关正交 —— 开关决定「能不能用」，顺序决定「先用谁」。
        """
        calls: list[str] = []
        patches = self._patch_all(calls)
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        aggregator.search_metadata(
            FakeClient(), TITLE, ARTIST, "", duration=200.0,
            use_itunes=False, order=("itunes", "netmusic"))
        self.assertNotIn("itunes", calls, "被 use_* 关掉的源不得被调用")
        self.assertEqual(calls[0], "netmusic")


# ---------------------------------------------------------------- 歌词


class FetchLyricsOrder(unittest.TestCase):
    """``fetch_lyrics`` 的接力顺序，以及裸歌名重试时的透传。"""

    def _patch_all(self, calls: list[str]):
        """三个歌词源都返回结果，并记录调用顺序。"""
        def make(source: str):
            """生成一个返回该源歌词的替身。"""
            def fake(*_args, **_kwargs):
                """记录调用并返回一条歌词。"""
                calls.append(source)
                return _lyrics(source)
            return fake

        return [
            mock.patch.object(aggregator.netmusic, "lyrics", make("netmusic")),
            mock.patch.object(aggregator.qqmusic, "lyrics", make("qqmusic")),
            mock.patch.object(aggregator.lrclib, "fetch_lyrics", make("lrclib")),
        ]

    def test_default_order_unchanged(self) -> None:
        """不传 order → 网易云优先（与改造前一致，命中即停）。"""
        calls: list[str] = []
        for patcher in self._patch_all(calls):
            patcher.start()
            self.addCleanup(patcher.stop)
        aggregator.fetch_lyrics(FakeClient(), TITLE, ARTIST, "", 200.0)
        self.assertEqual(calls, ["netmusic"])

    def test_custom_order_puts_lrclib_first(self) -> None:
        """``order=(lrclib, netmusic)`` → 先 LRCLIB。"""
        calls: list[str] = []
        for patcher in self._patch_all(calls):
            patcher.start()
            self.addCleanup(patcher.stop)
        aggregator.fetch_lyrics(
            FakeClient(), TITLE, ARTIST, "", 200.0, order=("lrclib", "netmusic"))
        self.assertEqual(calls[0], "lrclib")

    def test_order_survives_retry_without_artist(self) -> None:
        """带歌手搜不到时，裸歌名重试**也沿用传入的 order**。

        这是最容易漏的一处：递归调用里忘传 ``order`` 会让第二轮悄悄退回默认
        顺序，而那一轮往往才是真正出结果的那次 —— 用户刚调好的优先级到第二轮
        就失效，且没有任何提示。
        """
        calls: list[tuple[str, str]] = []

        def netmusic_lyrics(_client, _title, artist, **_kwargs):
            """记录「源 + 是否带歌手」，带歌手时返回空逼迫重试。"""
            calls.append(("netmusic", artist))
            return _lyrics() if not artist else None

        def qqmusic_lyrics(_client, _title, artist, **_kwargs):
            """同上。"""
            calls.append(("qqmusic", artist))
            return _lyrics() if not artist else None

        def lrclib_lyrics(_client, _title, artist, *_args, **_kwargs):
            """同上。"""
            calls.append(("lrclib", artist))
            return _lyrics() if not artist else None

        with mock.patch.object(aggregator.netmusic, "lyrics", netmusic_lyrics), \
                mock.patch.object(aggregator.qqmusic, "lyrics", qqmusic_lyrics), \
                mock.patch.object(aggregator.lrclib, "fetch_lyrics", lrclib_lyrics):
            result = aggregator.fetch_lyrics(
                FakeClient(), TITLE, ARTIST, "", 200.0,
                order=("lrclib", "netmusic", "qqmusic"))
        self.assertIsNotNone(result)
        first_round = [name for name, artist in calls if artist]
        second_round = [name for name, artist in calls if not artist]
        self.assertEqual(first_round, ["lrclib", "netmusic", "qqmusic"],
                         "第一轮应按自定义顺序")
        self.assertEqual(second_round[0], "lrclib",
                         "裸歌名重试必须沿用同一顺序，不得退回默认")


# ---------------------------------------------------------------- 封面


class FetchCoverOrder(unittest.TestCase):
    """``fetch_cover`` 的三步顺序与「候选自带图」的适用条件。"""

    def _patch_sources(self, calls: list[str]):
        """三个封面来源都返回字节，并记录调用顺序。"""
        def make(source: str):
            """生成返回图片字节的替身。"""
            def fake(*_args, **_kwargs):
                """记录调用并返回假图片。"""
                calls.append(source)
                return b"\x89PNG" + b"x" * 200, "image/png"
            return fake

        return [
            mock.patch.object(aggregator.itunes, "cover", make("itunes")),
            mock.patch.object(aggregator.coverart, "cover_for_release", make("coverart")),
            mock.patch.object(aggregator.netmusic, "song_cover_url",
                              lambda *_a, **_k: ""),
        ]

    def test_default_order_prefers_candidate(self) -> None:
        """不传 order → 国内源候选自带的图优先（与改造前一致）。"""
        calls: list[str] = []
        for patcher in self._patch_sources(calls):
            patcher.start()
            self.addCleanup(patcher.stop)
        cand = _candidate("网易云")
        cand.cover_url = "http://x/cover.jpg"
        cand.release_id = "rel-1"
        aggregator.fetch_cover(FakeClient(), cand)
        self.assertEqual(calls[0], "itunes", "默认先走候选自带图（下载也用 itunes.cover）")

    def test_custom_order_prefers_coverart(self) -> None:
        """``order=(coverart, candidate)`` → 先 CAA。"""
        calls: list[str] = []
        for patcher in self._patch_sources(calls):
            patcher.start()
            self.addCleanup(patcher.stop)
        cand = _candidate("网易云")
        cand.cover_url = "http://x/cover.jpg"
        cand.release_id = "rel-1"
        aggregator.fetch_cover(FakeClient(), cand, order=("coverart", "candidate"))
        self.assertEqual(calls[0], "coverart")

    def test_candidate_step_skipped_for_foreign_source(self) -> None:
        """候选来源不是国内源时，``candidate`` 这一步直接跳过。

        非国内源的候选即使带 cover_url 也是搜索结果缩略图，质量不如 CAA 的
        对应发行版扫描件 —— 这正是原实现里 ``domestic`` 判断存在的理由，
        顺序化之后必须原样保留。
        """
        calls: list[str] = []
        for patcher in self._patch_sources(calls):
            patcher.start()
            self.addCleanup(patcher.stop)
        cand = _candidate("MusicBrainz")
        cand.cover_url = "http://x/thumb.jpg"
        cand.release_id = "rel-1"
        aggregator.fetch_cover(FakeClient(), cand, order=("candidate", "coverart"))
        self.assertEqual(calls[0], "coverart",
                         "非国内源不得用候选自带图，应直接落到 CAA")


class OrderConstants(unittest.TestCase):
    """默认顺序常量必须与改造前的硬编码一致。"""

    def test_default_orders_match_legacy(self) -> None:
        """三条默认顺序逐项比对 —— 这是「默认行为一字不变」的唯一真值来源。"""
        self.assertEqual(aggregator.DEFAULT_METADATA_ORDER,
                         ("netmusic", "qqmusic", "musicbrainz", "itunes"))
        self.assertEqual(aggregator.DEFAULT_LYRICS_ORDER,
                         ("netmusic", "qqmusic", "lrclib"))
        self.assertEqual(aggregator.DEFAULT_COVER_ORDER,
                         ("candidate", "coverart", "itunes"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
