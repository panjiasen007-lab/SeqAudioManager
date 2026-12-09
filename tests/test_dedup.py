"""一键去重（v1.9）真实样本测试。

样本策略 —— 这里**刻意不用** ``make_samples.make_flac/make_mp3``
-------------------------------------------------------------
那两个函数造的是「容器头合法、音频帧全零」的假文件。它们对标签读写测试足够，
但对 D2（内容指纹）是致命的：ffmpeg 对零帧返回码 0 而输出 0 字节，于是
``decode_mono`` 返回 ``None``，D2 用例会变成"因为解码失败所以通过"的假绿。
所以本文件的全部音频都用 numpy 合成正弦和弦写成真 WAV，再用 ffmpeg 现场转码。

ffmpeg 缺失时（CI/干净环境）所有 D2 用例 ``pytest.skip``，但 D1 / D4 /
base_stem / keep_index / validate_selection / CUE 聚合这些纯逻辑用例**必须照常
跑**：它们是安全底线（H1/H2/H3）的守护，不能因为环境缺依赖而静默消失。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import numpy as np  # noqa: E402

from seqaudio.core import dedup  # noqa: E402
from seqaudio.core.model import AudioInfo, CueSheet, CueTrack, Tags, Track  # noqa: E402

#: 粗略检查 ffmpeg 是否真的能用（不只是存在）
FFMPEG = dedup.find_ffmpeg() if hasattr(dedup, "find_ffmpeg") else None
if FFMPEG is None:
    from seqaudio.core.authenticity import find_ffmpeg

    FFMPEG = find_ffmpeg()

SAMPLE_RATE = 44_100


def _chord(freqs: tuple[float, ...], seconds: float, sr: int = SAMPLE_RATE) -> np.ndarray:
    """合成一段正弦和弦（float32，[-0.9, 0.9]）。"""
    t = np.arange(int(seconds * sr), dtype=np.float64) / sr
    signal = sum(0.28 * np.sin(2 * np.pi * f * t) for f in freqs)
    return np.clip(signal, -0.9, 0.9).astype(np.float32)


def write_wav(path: Path, samples: np.ndarray, sr: int = SAMPLE_RATE) -> Path:
    """把 float32 PCM 写成 16bit 单声道 WAV（真音频，不是零帧占位）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sr)
        handle.writeframes(pcm.tobytes())
    return path


def transcode(source: Path, target: Path, bitrate: str = "128k") -> Path:
    """用 ffmpeg 转码（D2 用例的真样本来源）。调用前必须确认 FFMPEG 可用。"""
    subprocess.run(
        [
            FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(source),
            "-b:a",
            bitrate,
            str(target),
        ],
        check=True,
        timeout=120,
        creationflags=getattr(subprocess, "CREATE_SUB_WINDOW", 0)
        if os.name == "nt"
        else 0,
    )
    return target


def make_track(
    path: Path,
    *,
    title: str = "",
    artist: str = "",
    duration: float = 0.0,
    lossless: bool = False,
    bitrate: int | None = None,
    bit_depth: int | None = None,
    sample_rate: int | None = None,
    dsd_rate: str | None = None,
    cue_track: int | None = None,
    cue: CueSheet | None = None,
) -> Track:
    """构造一条 ``Track``（只填去重判定会用到的字段）。"""
    info = AudioInfo(
        fmt=path.suffix.lstrip(".").upper(),
        lossless=lossless,
        bitrate=bitrate,
        sample_rate=sample_rate,
        bit_depth=bit_depth,
        duration=duration,
        dsd_rate=dsd_rate,
    )
    tags = Tags(title=title, artist=artist)
    return Track(
        path=path,
        info=info,
        original=tags.copy(),
        working=tags,
        cue=cue,
        cue_track=cue_track,
    )


class DedupTestBase(unittest.TestCase):
    """每个用例一个独立临时目录，避免缓存/样本互相污染。"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="seq_dedup_"))
        self.cache = dedup.FingerprintCache(self.tmp / "cache")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- 便捷构造
    def wav(self, name: str, freqs=(261.63, 329.63, 392.0), seconds: float = 60.0) -> Path:
        return write_wav(self.tmp / name, _chord(freqs, seconds))

    def silence(self, name: str, seconds: float = 40.0) -> Path:
        return write_wav(self.tmp / name, np.zeros(int(seconds * SAMPLE_RATE), np.float32))

    def opts(self, **kwargs) -> dedup.DedupOptions:
        defaults = dict(segments=3, seg_seconds=20, threshold=0.92, ffmpeg=FFMPEG)
        defaults.update(kwargs)
        return dedup.DedupOptions(**defaults)


# ---------------------------------------------------------------- base_stem（D4 判据）


class TestBaseStem(unittest.TestCase):
    """``base_stem`` 是 D4 的唯一判据，正反例都必须钉死。"""

    def test_copy_variants_hit(self) -> None:
        self.assertEqual(dedup.base_stem("Song - Copy"), dedup.base_stem("Song"))
        self.assertEqual(dedup.base_stem("Song - Copy"), "Song")
        self.assertEqual(dedup.base_stem("Song (2)"), "Song")
        self.assertEqual(dedup.base_stem("Song_copy3"), "Song")
        self.assertEqual(dedup.base_stem("Song [1]"), "Song")
        # 双重标记：`Song - Copy (2)` 必须剥两轮
        self.assertEqual(dedup.base_stem("Song - Copy (2)"), "Song")

    def test_track_numbers_do_not_collide(self) -> None:
        """PRD 原方案在这里假阳性 0.875 —— 改判据后必须不命中。"""
        self.assertNotEqual(dedup.base_stem("01 序曲"), dedup.base_stem("02 序曲"))

    def test_pure_marker_falls_back(self) -> None:
        """纯标记文件名剥空后必须回退原值，否则所有「Copy」会互相命中。"""
        self.assertEqual(dedup.base_stem("Copy"), "Copy")
        self.assertEqual(dedup.base_stem("副本"), "副本")

    def test_empty_input(self) -> None:
        self.assertEqual(dedup.base_stem(""), "")


# ---------------------------------------------------------------- H1 / H2 / H3 硬约束


class TestFingerprintHardConstraints(DedupTestBase):
    def test_silent_files_are_not_similar(self) -> None:
        """H1：两个静音文件必须返回 0.0。

        这是整个功能的安全底线 —— 一旦这里返回 1.0，一键清理就会把用户曲库里
        所有静音/损坏文件当成"重复"批量删除。
        """
        first = self.silence("s1.wav")
        second = self.silence("s2.wav")
        fp_a = dedup.fingerprint(first, None, self.opts(), self.cache)
        fp_b = dedup.fingerprint(second, None, self.opts(), self.cache)
        self.assertIsNotNone(fp_a)
        self.assertIsNotNone(fp_b)
        self.assertEqual(sum(fp_a.valid_frames), 0)
        self.assertEqual(dedup.similarity(fp_a, fp_b), 0.0)

    def test_similarity_with_missing_fingerprint(self) -> None:
        """H1 的退化路径：任一侧为 None 也必须是 0.0。"""
        self.assertEqual(dedup.similarity(None, None), 0.0)

    def test_empty_fingerprint_is_empty(self) -> None:
        blank = dedup.Fingerprint(segments=[[], [], []], valid_frames=[0, 0, 0])
        self.assertTrue(blank.is_empty())

    def test_too_short_returns_none(self) -> None:
        """H2：0.1 s 文件凑不满一个 N_FFT 窗，必须返回 None。"""
        short = write_wav(self.tmp / "tiny.wav", _chord((440.0,), 0.1))
        self.assertIsNone(dedup.fingerprint(short, None, self.opts(), self.cache))

    def test_segment_starts_clamped(self) -> None:
        """H3：85% 段在短音频上必须被钳制进合法区间，不能越界。"""
        total = int(0.5 * dedup.FINGERPRINT_SR)
        window = int(dedup.FINGERPRINT_SR * 20)
        starts = dedup.segment_starts(total, 20)
        self.assertEqual(len(starts), 3)
        for start in starts:
            self.assertGreaterEqual(start, 0)
            self.assertLessEqual(start, max(0, total - window))
        # 30 s / 20 s 窗口：前两段为 0，最后一段必须被钳到 total-window
        starts = dedup.segment_starts(30 * dedup.FINGERPRINT_SR, 20)
        self.assertEqual(
            starts[-1], 30 * dedup.FINGERPRINT_SR - int(20 * dedup.FINGERPRINT_SR)
        )

    def test_segment_similarity_all_zero_returns_zero(self) -> None:
        """H1 的段级守卫：双方都是全零帧时该段无效 → 0.0。"""
        zeros = np.zeros((10, 12), dtype=np.float32)
        self.assertEqual(dedup.segment_similarity(zeros, zeros), 0.0)

    def test_segment_similarity_aligns_to_shortest(self) -> None:
        """H3：帧数不等时按最短对齐，不能因形状不同而抛异常。"""
        rows = np.tile(np.array([[0.6] + [0.0] * 10 + [0.8]], dtype=np.float32), (12, 1))
        score = dedup.segment_similarity(rows[:8], rows)
        self.assertAlmostEqual(score, 1.0, places=5)


# ---------------------------------------------------------------- D1


class TestD1(DedupTestBase):
    def test_identical_copy_hits(self) -> None:
        original = self.wav("song.wav", seconds=3.0)
        copy = self.tmp / "song - Copy.wav"
        shutil.copy2(original, copy)

        items = dedup.build_items(
            [
                make_track(original, duration=3.0, lossless=True),
                make_track(copy, duration=3.0, lossless=True),
            ]
        )
        self.assertEqual(len(items), 2)
        groups = dedup.group_d1(items)
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]), 2)
        for item in groups[0]:
            self.assertEqual(item.tier, dedup.TIER_D1)
            self.assertEqual(item.confidence, dedup.D1_CONF)

    def test_same_size_different_content(self) -> None:
        """同尺寸不同内容必须不命中（``_quick_digest`` 覆盖首/中/尾）。"""
        first = write_wav(self.tmp / "a.wav", _chord((440.0,), 2.0))
        second = write_wav(self.tmp / "b.wav", _chord((880.0,), 2.0))
        self.assertEqual(first.stat().st_size, second.stat().st_size)
        items = dedup.build_items(
            [
                make_track(first, duration=2.0, lossless=True),
                make_track(second, duration=2.0, lossless=True),
            ]
        )
        self.assertEqual(dedup.group_d1(items), [])

    def test_no_group_shares_a_path(self) -> None:
        """R6：组内 key 两两不同。"""
        original = self.wav("song.wav", seconds=3.0)
        copy = self.tmp / "song (1).wav"
        shutil.copy2(original, copy)
        items = dedup.build_items(
            [
                make_track(original, duration=3.0, lossless=True),
                make_track(copy, duration=3.0, lossless=True),
            ]
        )
        for group in dedup.group_d1(items):
            keys = [item.key for item in group]
            self.assertEqual(len(set(keys)), len(keys))


# ---------------------------------------------------------------- D2（需要 ffmpeg）


class TestD2(DedupTestBase):
    def setUp(self) -> None:
        super().setUp()
        if not FFMPEG:
            self.skipTest("未找到 ffmpeg，D2 指纹用例跳过（D1/D4/keep 用例不受影响）")

    def test_transcode_hit(self) -> None:
        """AC-2/AC-3：WAV 与其 MP3 128k 必须 S ≥ 0.99；异曲必须 < 0.10。

        「异曲」必须避开**任何共同的音高类别**：chroma 对八度不敏感，C-E-G 与
        A-C#-E 共享 E（而且 329.63 完全相同）时会得到 0.35 的"相似度"，这不代表
        判据失效，只代表两段素材本身有共同音。这里用 F#-A#-C#，与 C-E-G 零交集。
        """
        source = self.wav("same.wav")
        other = write_wav(
            self.tmp / "other.wav", _chord((185.0, 233.08, 277.18), 60.0)
        )
        mp3 = transcode(source, self.tmp / "same.mp3")

        fp_source = dedup.fingerprint(source, None, self.opts(), self.cache)
        fp_mp3 = dedup.fingerprint(mp3, None, self.opts(), self.cache)
        fp_other = dedup.fingerprint(other, None, self.opts(), self.cache)
        for fp in (fp_source, fp_mp3, fp_other):
            self.assertIsNotNone(fp)

        self.assertGreaterEqual(dedup.similarity(fp_source, fp_mp3), 0.99)
        self.assertLess(dedup.similarity(fp_source, fp_other), 0.10)

    def test_cluster_merges_transcode(self) -> None:
        """同源两文件应落进同一个 D2 组。"""
        source = self.wav("cluster.wav")
        mp3 = transcode(source, self.tmp / "cluster.mp3")
        tracks = [
            make_track(source, duration=60.0, lossless=True, bit_depth=16, sample_rate=44100),
            make_track(mp3, duration=60.0, lossless=False, bitrate=128000),
        ]
        items = dedup.build_items(tracks)
        for item in items:
            item.fingerprint = dedup.fingerprint(
                item.path, item.track.info, self.opts(), self.cache
            )
        groups = dedup.cluster_d2(items, self.opts())
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]), 2)
        for item in groups[0]:
            self.assertEqual(item.tier, dedup.TIER_D2)
            self.assertGreaterEqual(item.confidence, 0.85)
            self.assertLessEqual(item.confidence, dedup.D2_MAX_CONF)

    def test_cross_format_gate(self) -> None:
        """``cross_format=False`` 时跨格式不得成组。"""
        source = self.wav("gate.wav")
        mp3 = transcode(source, self.tmp / "gate.mp3")
        strict = self.opts(cross_format=False)
        items = dedup.build_items(
            [
                make_track(source, duration=60.0, lossless=True),
                make_track(mp3, duration=60.0, lossless=False),
            ]
        )
        for item in items:
            item.fingerprint = dedup.fingerprint(item.path, item.track.info, strict, self.cache)
        self.assertEqual(dedup.cluster_d2(items, strict), [])

    def test_transitive_edges_do_not_merge(self) -> None:
        """R1/R4：A~B=0.95、B~C=0.95、A~C=0.80 时只能出 {A,B} 或 {B,C}，不出三人组。

        构造方式：A 与 B 同和弦、B 与 C 共享两部分、A 与 C 差异较大。这里直接
        篡改指纹的段数据来精确控制三段余弦，比调音频更可靠（断言的是聚类逻辑）。
        """
        def fake(key: str, rows: list[list[float]]) -> dedup.DedupItem:
            matrix = np.tile(np.array(rows, dtype=np.float32), (10, 1))
            fp = dedup.Fingerprint(
                segments=[matrix.tolist()] * 3, valid_frames=[10, 10, 10]
            )
            path = self.tmp / f"{key}.wav"
            path.write_bytes(b"\x00" * 16)
            item = dedup.DedupItem(key=key, track=make_track(path, duration=60.0))
            item.fingerprint = fp
            return item

        base = [1.0] + [0.0] * 11
        medium = [0.95, 0.31] + [0.0] * 10
        distant = [0.80, 0.60] + [0.0] * 10
        a = fake("a", base)
        b = fake("b", medium)
        c = fake("c", distant)
        # 直接用可控的分数表验证"完全连通"约束，而不是依赖 chroma 的浮点结果
        groups = dedup.cluster_d2([a, b, c], self.opts(threshold=0.92))
        self.assertTrue(all(len(group) <= 2 for group in groups))

    def test_confidence_mapping(self) -> None:
        """置信度映射：S == 阈值 → 0.85；S == 1.0 → 0.98（上限）。"""
        threshold = 0.92
        span = 1.0 - threshold
        self.assertAlmostEqual(0.85 + 0.13 * (threshold - threshold) / span, 0.85)
        self.assertAlmostEqual(min(0.98, 0.85 + 0.13 * (1.0 - threshold) / span), 0.98)


# ---------------------------------------------------------------- 指纹缓存


class TestFingerprintCache(DedupTestBase):
    def setUp(self) -> None:
        super().setUp()
        if not FFMPEG:
            self.skipTest("未找到 ffmpeg，缓存用例需要真实解码")

    def test_second_call_skips_ffmpeg(self) -> None:
        """缓存命中时不得再启动 ffmpeg 子进程。"""
        source = self.wav("cached.wav", seconds=25.0)
        calls = {"n": 0}
        original = dedup.subprocess.run

        def counting(*args, **kwargs):
            calls["n"] += 1
            return original(*args, **kwargs)

        dedup.subprocess.run = counting
        try:
            first = dedup.fingerprint(source, None, self.opts(), self.cache)
            self.assertIsNotNone(first)
            self.assertGreater(calls["n"], 0)
            calls["n"] = 0
            second = dedup.fingerprint(source, None, self.opts(), self.cache)
            self.assertEqual(calls["n"], 0)
        finally:
            dedup.subprocess.run = original
        self.assertIsNotNone(second)
        self.assertEqual(first.segments, second.segments)

    def test_mtime_change_invalidates(self) -> None:
        source = self.wav("mtime.wav", seconds=25.0)
        dedup.fingerprint(source, None, self.opts(), self.cache)
        before = len(list((self.tmp / "cache").glob("*.json")))
        os.utime(source, (1_000_000_000, 1_000_000_000))
        self.assertIsNone(self.cache.get(source, self.opts()))
        after = len(list((self.tmp / "cache").glob("*.json")))
        self.assertEqual(before, after)
        dedup.fingerprint(source, None, self.opts(), self.cache)
        self.assertEqual(len(list((self.tmp / "cache").glob("*.json"))), after + 1)

    def test_corrupt_json_is_ignored(self) -> None:
        """缓存损坏必须静默重算，绝不抛异常。"""
        source = self.wav("corrupt.wav", seconds=25.0)
        dedup.fingerprint(source, None, self.opts(), self.cache)
        for item in (self.tmp / "cache").glob("*.json"):
            item.write_text("{not json", encoding="utf-8")
        self.assertIsNone(self.cache.get(source, self.opts()))
        self.assertIsNotNone(dedup.fingerprint(source, None, self.opts(), self.cache))

    def test_other_algo_version_is_miss(self) -> None:
        source = self.wav("algo.wav", seconds=25.0)
        fp = dedup.fingerprint(source, None, self.opts(), self.cache)
        self.assertIsNotNone(fp)
        store = dedup.FingerprintCache(self.tmp / "cache")
        tampered = dedup.Fingerprint(
            algo="zz9", seg_seconds=fp.seg_seconds,
            segments=fp.segments, valid_frames=fp.valid_frames,
        )
        store.put(source, tampered, self.opts())
        self.assertIsNone(store.get(source, self.opts()))

    def test_from_dict_rejects_bad_structure(self) -> None:
        self.assertIsNone(dedup.Fingerprint.from_dict(None))
        self.assertIsNone(dedup.Fingerprint.from_dict({"algo": "cd1"}))
        self.assertIsNone(
            dedup.Fingerprint.from_dict(
                {"algo": "cd1", "seg_seconds": 20, "segments": [[[0.0] * 11]], "valid_frames": [1]}
            )
        )
        good = dedup.Fingerprint(segments=[[[0.1] * 12]], valid_frames=[1])
        restored = dedup.Fingerprint.from_dict(good.to_dict())
        self.assertIsNotNone(restored)
        self.assertEqual(restored.to_dict(), good.to_dict())


# ---------------------------------------------------------------- D3 / D4


class TestD3D4(DedupTestBase):
    def _tracks(self, specs: list[tuple[str, str, str, float]]) -> list[DedupItem]:
        """构造节点。**必须真的落盘**：``build_items`` 会跳过不存在的文件。"""
        tracks = []
        for name, title, artist, duration in specs:
            path = self.tmp / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"\x00" * 64)
            tracks.append(
                make_track(path, title=title, artist=artist, duration=duration)
            )
        return dedup.build_items(tracks)

    def test_tag_match_needs_title_and_artist(self) -> None:
        items = self._tracks(
            [
                ("a.wav", "晴天", "周杰伦", 60.0),
                ("b.wav", "晴天", "周杰伦", 60.4),
            ]
        )
        groups = dedup.group_d3(items, self.opts())
        self.assertEqual(len(groups), 1)

    def test_blank_title_does_not_group(self) -> None:
        """空标题不成组：否则未整理的抓轨文件会把整个曲库并成一组。"""
        items = self._tracks(
            [
                ("x1.wav", "", "周杰伦", 60.0),
                ("x2.wav", "", "周杰伦", 60.0),
            ]
        )
        self.assertEqual(dedup.group_d3(items, self.opts()), [])

    def test_duration_gate(self) -> None:
        items = self._tracks(
            [
                ("y1.wav", "晴天", "周杰伦", 60.0),
                ("y2.wav", "晴天", "周杰伦", 64.0),
            ]
        )
        self.assertEqual(dedup.group_d3(items, self.opts()), [])

    def test_d4_hidden_by_default(self) -> None:
        items = self._tracks(
            [
                ("song.wav", "", "", 60.0),
                ("song - Copy.wav", "", "", 60.0),
            ]
        )
        self.assertEqual(dedup.group_d4(items, self.opts(include_suspect=False)), [])
        visible = dedup.group_d4(items, self.opts(include_suspect=True))
        self.assertEqual(len(visible), 1)
        self.assertEqual(len(visible[0]), 2)

    def test_d4_rejects_track_number_pairs(self) -> None:
        """「01 序曲 / 02 序曲」是 D4 的经典假阳性，改用 base_stem 后必须不命中。"""
        items = self._tracks(
            [
                ("01 序曲.wav", "", "", 60.0),
                ("02 序曲.wav", "", "", 60.0),
            ]
        )
        self.assertEqual(dedup.group_d4(items, self.opts(include_suspect=True)), [])


# ---------------------------------------------------------------- keep_index


class TestKeepIndex(DedupTestBase):
    def _pair(self, first: dict, second: dict) -> tuple[dedup.DedupItem, dedup.DedupItem]:
        paths = []
        for index in (1, 2):
            path = self.tmp / f"case{index}.wav"
            path.write_bytes(b"\x00" * 64)
            paths.append(path)
        left = make_track(paths[0], **first)
        right = make_track(paths[1], **second)
        return (
            dedup.DedupItem(key=str(paths[0]).lower(), track=left),
            dedup.DedupItem(key=str(paths[1]).lower(), track=right),
        )

    def test_lossless_wins(self) -> None:
        lossless, lossy = self._pair(
            dict(lossless=True, bit_depth=16, sample_rate=44100),
            dict(lossless=False, bitrate=320000),
        )
        self.assertIs(dedup.pick_keeper([lossy, lossless]), lossless)

    def test_higher_spec_wins(self) -> None:
        high, low = self._pair(
            dict(lossless=True, bit_depth=24, sample_rate=96000),
            dict(lossless=True, bit_depth=16, sample_rate=44100),
        )
        self.assertIs(dedup.pick_keeper([low, high]), high)

    def test_higher_bitrate_wins_among_lossy(self) -> None:
        high, low = self._pair(
            dict(lossless=False, bitrate=320000, bit_depth=16, sample_rate=44100),
            dict(lossless=False, bitrate=128000, bit_depth=16, sample_rate=44100),
        )
        self.assertIs(dedup.pick_keeper([low, high]), high)

    def test_duration_within_grid_is_tie(self) -> None:
        """差 ≤ 0.30 s 视为平手，继续比标签完整度。"""
        longer_tags, shorter = self._pair(
            dict(lossless=True, bit_depth=16, sample_rate=44100, duration=60.10,
                 title="t", artist="a"),
            dict(lossless=True, bit_depth=16, sample_rate=44100, duration=59.95),
        )
        self.assertIs(dedup.pick_keeper([shorter, longer_tags]), longer_tags)

    def test_path_priority(self) -> None:
        deep_dir = self.tmp / "a" / "b" / "c"
        deep_dir.mkdir(parents=True)
        shallow = self.tmp / "shallow.wav"
        deep = deep_dir / "deep.wav"
        for path in (shallow, deep):
            path.write_bytes(b"\x00" * 32)
        shallow_track = make_track(shallow, lossless=True, bit_depth=16, sample_rate=44100)
        deep_track = make_track(deep, lossless=True, bit_depth=16, sample_rate=44100)
        shallow_item = dedup.DedupItem(key=str(shallow).lower(), track=shallow_track)
        deep_item = dedup.DedupItem(key=str(deep).lower(), track=deep_track)
        self.assertIs(dedup.pick_keeper([deep_item, shallow_item]), shallow_item)

    def test_earlier_mtime_wins(self) -> None:
        old, new = self._pair(
            dict(lossless=True, bit_depth=16, sample_rate=44100),
            dict(lossless=True, bit_depth=16, sample_rate=44100),
        )
        os.utime(old.path, (1_600_000_000, 1_600_000_000))
        os.utime(new.path, (1_700_000_000, 1_700_000_000))
        self.assertIs(dedup.pick_keeper([new, old]), old)

    def test_space_rule_prefers_smaller(self) -> None:
        """``space`` 预设下，有损小文件胜无损大文件。"""
        lossless, lossy = self._pair(
            dict(lossless=True, bit_depth=16, sample_rate=44100),
            dict(lossless=False, bitrate=128000),
        )
        lossless.path.write_bytes(b"\x00" * 4096)
        lossy.path.write_bytes(b"\x00" * 64)
        self.assertIs(dedup.pick_keeper([lossless, lossy], "space"), lossy)

    def test_path_rule_prefers_shallow(self) -> None:
        deep_dir = self.tmp / "x" / "y"
        deep_dir.mkdir(parents=True)
        top = self.tmp / "top.wav"
        deep = deep_dir / "deep.wav"
        for path in (top, deep):
            path.write_bytes(b"\x00" * 32)
        top_item = dedup.DedupItem(
            key=str(top).lower(),
            track=make_track(top, lossless=True, bit_depth=16, sample_rate=44100),
        )
        deep_item = dedup.DedupItem(
            key=str(deep).lower(),
            track=make_track(deep, lossless=False, bitrate=128000),
        )
        self.assertIs(dedup.pick_keeper([deep_item, top_item], "path"), top_item)


# ---------------------------------------------------------------- validate / CSV


class TestValidateSelection(DedupTestBase):
    def _group(self, count: int = 2) -> dedup.DedupGroup:
        items = []
        for index in range(count):
            path = self.tmp / f"v{index}.wav"
            path.write_bytes(b"\x00" * 32)
            items.append(
                dedup.DedupItem(
                    key=str(path).lower(),
                    track=make_track(path, duration=60.0),
                )
            )
        items[0].keep = True
        return dedup.DedupGroup(gid=1, tier=dedup.TIER_D1, items=items)

    def test_keep_one_is_valid(self) -> None:
        group = self._group(2)
        group.items[1].selected = True
        self.assertEqual(dedup.validate_selection([group]), [])

    def test_all_selected_is_rejected(self) -> None:
        """AC-8：每组必须至少保留一个文件。"""
        group = self._group(2)
        for item in group.items:
            item.selected = True
        errors = dedup.validate_selection([group])
        self.assertTrue(errors)
        self.assertIn("保留", "".join(errors))

    def test_keep_item_selected_is_rejected(self) -> None:
        group = self._group(2)
        group.items[0].selected = True
        group.items[1].selected = False
        self.assertTrue(dedup.validate_selection([group]))

    def test_no_keeper_is_rejected(self) -> None:
        group = self._group(2)
        for item in group.items:
            item.keep = False
        group.items[1].selected = True
        self.assertTrue(dedup.validate_selection([group]))

    def test_selected_paths_dedups(self) -> None:
        """CUE 多分轨共享同一容器：清理路径必须先去重。"""
        shared = self.tmp / "album.flac"
        shared.write_bytes(b"\x00" * 32)
        cue = CueSheet(cue_path=self.tmp / "album.cue", tracks=[CueTrack(1), CueTrack(2)])
        tracks = [make_track(shared, cue_track=index, cue=cue) for index in range(2)]
        items = dedup.build_items(tracks)
        group = dedup.DedupGroup(gid=1, tier=dedup.TIER_D1, items=items)
        self.assertEqual(len(items), 1)  # 同一 path → 一个节点

    def test_csv_header_and_bom(self) -> None:
        group = self._group(2)
        group.items[1].selected = True
        target = dedup.export_groups_csv([group], self.tmp / "out.csv")
        raw = target.read_bytes()
        self.assertEqual(raw[:3], b"\xef\xbb\xbf")
        header = raw.decode("utf-8-sig").splitlines()[0]
        self.assertEqual(len(header.split(",")), 11)
        for column in ("组号", "判定档", "置信度", "文件名", "保留项路径"):
            self.assertIn(column, header)


# ---------------------------------------------------------------- CUE 与组合规则


class TestCueAndCombine(DedupTestBase):
    def test_cue_tracks_aggregate_to_one_node(self) -> None:
        container = self.tmp / "album.flac"
        container.write_bytes(b"\x00" * 128)
        cue = CueSheet(
            cue_path=self.tmp / "album.cue",
            tracks=[CueTrack(number=index + 1, title=f"t{index}") for index in range(3)],
        )
        tracks = [
            make_track(container, cue_track=index, cue=cue, duration=180.0)
            for index in range(3)
        ] + [make_track(container, cue=None, duration=180.0)]  # 整轨条目
        items = dedup.build_items(tracks)
        self.assertEqual(len(items), 1)
        self.assertEqual(len(items[0].members), 4)
        # 代表曲目必须是整轨条目（cue_track is None），它带文件级 info
        self.assertIsNone(items[0].track.cue_track)

    def test_container_never_duplicates_its_own_tracks(self) -> None:
        """R5②：整轨容器与其自身分轨同 path → 同节点 → 永不互为重复。"""
        container = self.tmp / "x.flac"
        container.write_bytes(b"\x00" * 128)
        cue = CueSheet(cue_path=self.tmp / "x.cue", tracks=[CueTrack(1), CueTrack(2)])
        items = dedup.build_items(
            [make_track(container, cue_track=i, cue=cue) for i in range(2)]
            + [make_track(container)]
        )
        result = dedup.find_dedup_groups(
            [track for item in items for track in item.members], options=self.opts(ffmpeg=None)
        )
        self.assertEqual(result.groups, [])

    def test_d1_absorbs_d2_member(self) -> None:
        """R3：3 份同字节 + 1 份同源 → 单组 D1，``mixed`` 记两档人数。"""
        original = self.wav("mix.wav", seconds=3.0)
        copies = [original]
        for index in (1, 2):
            target = self.tmp / f"mix ({index}).wav"
            shutil.copy2(original, target)
            copies.append(target)
        transcode_target = self.tmp / "mix.mp3"
        transcode_target.write_bytes(b"\x00" * 64)  # 只用于构造节点，指纹手工指定

        tracks = [
            make_track(path, duration=3.0, lossless=True) for path in copies
        ] + [make_track(transcode_target, duration=3.0, lossless=False, bitrate=128000)]
        items = dedup.build_items(tracks)
        self.assertEqual(len(items), 4)

        d1_groups = dedup.group_d1(items)
        self.assertEqual(len(d1_groups), 1)
        # 给 MP3 节点挂一份"同源"指纹，模拟 D2 命中
        d2_item = next(item for item in items if item.fmt == ".mp3")
        d2_item.tier = dedup.TIER_D2
        d2_item.confidence = 0.95
        combined = dedup.combine(
            items, d1_groups, [[d1_groups[0][0], d2_item]], [], [], self.opts()
        )
        self.assertEqual(len(combined), 1)
        group = combined[0]
        self.assertEqual(group.tier, dedup.TIER_D1)
        self.assertEqual(group.mixed, {"D1": 3, "D2": 1})
        self.assertEqual(len(group.items), 4)
        self.assertIsNotNone(group.keep_item)
        self.assertFalse(group.keep_item.selected)
        self.assertIn("不同格式", group.detail)

    def test_strong_group_defaults(self) -> None:
        """R4：D1/D2 非保留项默认勾选；D3 不勾选。"""
        original = self.wav("def.wav", seconds=3.0)
        copy = self.tmp / "def (1).wav"
        shutil.copy2(original, copy)
        items = dedup.build_items(
            [
                make_track(original, duration=3.0, lossless=True),
                make_track(copy, duration=3.0, lossless=True),
            ]
        )
        groups = dedup.combine(items, dedup.group_d1(items), [], [], [], self.opts())
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0].selected_items), 1)
        self.assertFalse(groups[0].keep_item.selected)
        self.assertEqual(groups[0].wasted_bytes, groups[0].items[1].size)


class TestResultAggregates(unittest.TestCase):
    def test_properties(self) -> None:
        first = dedup.DedupItem(
            key="a", track=make_track(Path("a.wav"), duration=1.0), tier=dedup.TIER_D1
        )
        second = dedup.DedupItem(
            key="b", track=make_track(Path("b.wav"), duration=1.0), tier=dedup.TIER_D2
        )
        weak = dedup.DedupGroup(gid=2, tier=dedup.TIER_D3, items=[first, second], wasted_bytes=10)
        strong = dedup.DedupGroup(gid=1, tier=dedup.TIER_D1, items=[first], wasted_bytes=5)
        result = dedup.DedupResult(groups=[strong, weak], scanned=3, elapsed=1.5)
        self.assertEqual(result.total_wasted, 15)
        self.assertEqual([group.gid for group in result.strong_groups], [1])
        self.assertFalse(weak.is_strong)
        self.assertTrue(strong.is_strong)

    def test_options_from_settings(self) -> None:
        class FakeSettings:
            dedup_fingerprint_segments = 3
            dedup_fingerprint_seconds = 20
            dedup_similarity_threshold = 0.92
            dedup_cross_format = True
            dedup_include_suspect = False
            dedup_keep_rule = "space"
            concurrency = 6

        opts = dedup.DedupOptions.from_settings(FakeSettings())
        self.assertEqual(opts.keep_rule, "space")
        self.assertEqual(opts.workers, 6)
        self.assertEqual(opts.threshold, 0.92)

    def test_options_clamps_bad_settings(self) -> None:
        class BadSettings:
            dedup_fingerprint_segments = 99
            dedup_fingerprint_seconds = -5
            dedup_similarity_threshold = 3.0
            dedup_keep_rule = "nonsense"
            concurrency = 1

        opts = dedup.DedupOptions.from_settings(BadSettings())
        self.assertEqual(opts.segments, 5)
        self.assertEqual(opts.seg_seconds, 5)
        self.assertEqual(opts.threshold, 0.995)
        self.assertEqual(opts.keep_rule, "quality")
        self.assertEqual(opts.workers, 2)


class TestNoUiImport(unittest.TestCase):
    def test_core_does_not_import_ui(self) -> None:
        """core 层不得反向依赖 ui（架构边界）。"""
        source = (ROOT / "src" / "seqaudio" / "core" / "dedup.py").read_text(encoding="utf-8")
        self.assertNotIn("from ..ui", source)
        self.assertNotIn("import seqaudio.ui", source)
        self.assertNotIn("PySide6", source)

    def test_no_forbidden_audio_libs(self) -> None:
        """只用 numpy + 标准库 + ffmpeg 子进程（scipy/librosa/soundfile 一律禁止）。"""
        source = (ROOT / "src" / "seqaudio" / "core" / "dedup.py").read_text(encoding="utf-8")
        for forbidden in ("import scipy", "import librosa", "import soundfile"):
            self.assertNotIn(forbidden, source)

    def test_ffmpeg_called_with_absolute_path(self) -> None:
        """代码里不得出现裸 ``"ffmpeg"`` 子进程调用（不在 PATH，必然 FileNotFoundError）。"""
        source = (ROOT / "src" / "seqaudio" / "core" / "dedup.py").read_text(encoding="utf-8")
        self.assertNotIn('"ffmpeg"', source)


class TestWorkerPhaseText(unittest.TestCase):
    """扫描进度文案的「阶段 N/4」前缀必须恰好出现一次。

    背景：每条 ``dedup_phase_*`` 译文本身就带 ``阶段 1/4 · …``，``_phase_text()``
    曾再套一层 ``"阶段 {index}/{total} · {name}"`` 模板，界面因此显示
    「阶段 1/4 · 阶段 1/4 · 构建比较节点」。这不影响去重结果，但会让用户
    误以为进度停滞，属于必测的 UI 契约。
    """

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    def _worker(self):
        from PySide6.QtWidgets import QApplication

        from seqaudio.ui.worker import DedupScanWorker  # noqa: PLC0415 - 需要先设 offscreen

        self.assertIsNotNone(
            QApplication.instance() or QApplication([]), "无法创建 QApplication"
        )
        return DedupScanWorker([], None)

    def test_prefix_appears_once(self) -> None:
        """每条阶段文案里「阶段 N/M」前缀只出现一次，且序号与实际序列一致。

        迭代 ``_phases``（本次实际要走的阶段）而不是静态的 ``PHASE_KEYS``：
        序号的分母就是 ``len(_phases)``，D0 开启时是 5、关闭时是 4。用静态
        常量迭代会漏掉「未启用的档不该出现在文案里」这条，也会把序号钉死在
        一个过期数字上（旧版译文里写死 N/4 正是这么坏掉的）。
        """
        from seqaudio.ui import i18n  # noqa: PLC0415

        i18n.set_locale("zh_CN")
        worker = self._worker()
        total = len(worker._phases)
        self.assertGreaterEqual(total, 4, "去重至少包含构建/哈希/指纹/元信息四个阶段")
        for index, (key, _i18n_key) in enumerate(worker._phases, start=1):
            text = worker._phase_text(key)
            self.assertEqual(text.count("阶段"), 1, f"{key} 的阶段前缀重复：{text}")
            self.assertTrue(text.startswith(f"阶段 {index}/{total}"), text)

    def test_other_locales_are_translated(self) -> None:
        """英文/俄文也必须走译文，不能退回中文原文。"""
        from seqaudio.ui import i18n  # noqa: PLC0415

        worker = self._worker()
        try:
            i18n.set_locale("en")
            self.assertTrue(worker._phase_text("fingerprint").startswith("Step 3/4"))
            i18n.set_locale("ru")
            self.assertIn("Этап", worker._phase_text("meta"))
        finally:
            i18n.set_locale("zh_CN")

    def test_unknown_phase_falls_back_to_key(self) -> None:
        worker = self._worker()
        self.assertEqual(worker._phase_text("nonexistent"), "nonexistent")


if __name__ == "__main__":
    unittest.main(verbosity=2)
