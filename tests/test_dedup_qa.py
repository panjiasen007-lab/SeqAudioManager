"""去重模块 QA 独立测试（H 系列安全底线 + D1~D4 边界 + CUE 聚合 + 配置钳制）。

运行：``python -m pytest tests/test_dedup_qa.py -q``

设计原则：
* 只用**真实音频**（合成正弦波经 wave 写出），不使用 ``make_samples`` 里的假音频；
* ffmpeg 相关用例在缺 ffmpeg 时 skip，其余用例无条件执行；
* 每条断言都对应 PRD / 设计文档里的明确条款，注释里标注出处。
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from seqaudio.core import dedup as dedup_mod  # noqa: E402
from seqaudio.core.authenticity import find_ffmpeg  # noqa: E402
from seqaudio.core.dedup import (  # noqa: E402
    TIER_D1,
    TIER_D2,
    TIER_D3,
    TIER_D4,
    DedupGroup,
    DedupItem,
    DedupOptions,
    base_stem,
    find_dedup_groups,
    fingerprint,
    group_d1,
    segment_starts,
    similarity,
    validate_selection,
)
from seqaudio.core.model import AudioInfo, CueSheet, CueTrack, Track  # noqa: E402
from seqaudio.core.probe import expand_cue_tracks  # noqa: E402

FFMPEG = find_ffmpeg()
NEED_FFMPEG = unittest.skipUnless(FFMPEG, "需要 ffmpeg")


# ------------------------------------------------------------------ 样本工厂


def make_tone(
    path: Path,
    freqs: tuple[float, ...] = (261.63, 329.63, 392.0),
    dur: float = 25.0,
    sr: int = 44100,
    amp: float = 0.2,
) -> Path:
    """写一段真实可解码的 WAV（多个正弦叠加，含谐波以避免纯单音退化）。"""
    t = np.arange(int(sr * dur)) / sr
    sig = np.zeros_like(t)
    for index, freq in enumerate(freqs):
        # 每加一个泛音做轻微衰减，让 chroma 有真实音高分布
        sig += np.sin(2.0 * np.pi * freq * (index + 1) * t) * (amp / (index + 1))
    pcm = np.clip(sig, -1.0, 1.0) * 32767.0
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sr)
        handle.writeframes(pcm.astype("<i2").tobytes())
    return path


def make_silence(path: Path, dur: float = 40.0, sr: int = 44100) -> Path:
    """全零 PCM 的 WAV（H1 样本：能正常解码，但没有任何音高能量）。"""
    frames = np.zeros(int(sr * dur), dtype="<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sr)
        handle.writeframes(frames.tobytes())
    return path


def transcode(src: Path, dst: Path, bitrate: str = "320k") -> Path:
    """用 ffmpeg 转码（320k MP3 用于 D2 断言）。"""
    subprocess.run(
        [
            FFMPEG,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(src),
            "-b:a",
            bitrate,
            str(dst),
            "-y",
        ],
        check=True,
        capture_output=True,
    )
    return dst


def info_for(path: Path, duration: float, lossless: bool = True, bitrate: int = 1_411_200) -> Track:
    """按已知参数构造 Track（不依赖 probe，避免测试被探测器行为污染）。"""
    return Track(
        path=path,
        info=AudioInfo(
            fmt=path.suffix.upper().lstrip("."),
            lossless=lossless,
            bitrate=bitrate,
            sample_rate=44100,
            bit_depth=16,
            channels=2,
            duration=duration,
            file_size=path.stat().st_size if path.exists() else 0,
        ),
    )


def make_item(path: Path, tier: str = TIER_D1, duration: float = 25.0) -> DedupItem:
    return DedupItem(key=str(path.resolve()).lower(), track=info_for(path, duration), tier=tier)


class _TmpCase(unittest.TestCase):
    """统一临时目录管理；同类样本只生成一次（音频合成较慢）。"""

    _cache: dict[str, Path] = {}
    _cache_root: Path | None = None

    @classmethod
    def setUpClass(cls) -> None:
        if _TmpCase._cache_root is None:
            _TmpCase._cache_root = Path(tempfile.mkdtemp(prefix="seq_dedupqa_"))

    @classmethod
    def shared(cls, name: str, builder) -> Path:
        assert _TmpCase._cache_root is not None
        if name not in cls._cache:
            cls._cache[name] = builder(_TmpCase._cache_root / name)
        return cls._cache[name]

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="seq_dedupqa_case_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)


# ================================================================== A. 安全底线


class TestSafetyFloor(_TmpCase):
    """A 组：任何一条失守都会导致用户误删文件，最高优先级。"""

    @NEED_FFMPEG
    def test_a1_two_silence_files_are_not_identical(self) -> None:
        """H1：两个 40 s 静音文件 → similarity == 0.0，绝不能是 1.0。"""
        left = self.shared("silent_a.wav", make_silence)
        right = self.shared("silent_b.wav", make_silence)
        fp_left = fingerprint(left)
        fp_right = fingerprint(right)
        self.assertIsNotNone(fp_left, "静音文件应能被解码成指纹（段全无效）")
        self.assertIsNotNone(fp_right)
        assert fp_left is not None and fp_right is not None
        self.assertTrue(fp_left.is_empty(), "静音文件所有段的 valid_frames 必须为 0")
        self.assertTrue(fp_right.is_empty())
        score = similarity(fp_left, fp_right)
        self.assertEqual(score, 0.0, f"静音 == 静音 必须为 0.0，实际 {score}")

    def test_a2_zero_byte_wav_returns_none(self) -> None:
        """空文件不得产出指纹。"""
        empty = self.tmp / "empty.wav"
        empty.write_bytes(b"")
        self.assertIsNone(fingerprint(empty, options=DedupOptions(ffmpeg=FFMPEG)))

    def test_a3_corrupt_flac_returns_none(self) -> None:
        """100 字节乱码冒充 .flac → None（不得靠"空 PCM 互相相似"混过去）。"""
        broken = self.tmp / "broken.flac"
        rng = np.random.default_rng(20240501)
        broken.write_bytes(rng.integers(0, 256, size=100, dtype=np.uint8).tobytes())
        self.assertIsNone(fingerprint(broken, options=DedupOptions(ffmpeg=FFMPEG)))

    @NEED_FFMPEG
    def test_a4_too_short_audio_returns_none(self) -> None:
        """H2：0.1 s 文件 → None（设计文档「总时长 < 0.5 s 直接 None」）。

        1 s 文件在设计上 **允许** 产出指纹（门槛是 0.5 s），因此这里断言的是
        「0.1 s 必须 None」这一硬条款，并额外验证 1 s 文件即便产出指纹也不会
        与其他片段的指纹虚假相同 —— 那才是 H2 真正要防的风险。
        """
        tiny = self.tmp / "tiny.wav"
        make_tone(tiny, dur=0.1)
        self.assertIsNone(fingerprint(tiny, options=DedupOptions(ffmpeg=FFMPEG)))

        one_sec = self.tmp / "one_sec.wav"
        other_sec = self.tmp / "one_sec_other.wav"
        make_tone(one_sec, freqs=(261.63, 329.63, 392.0), dur=1.0)
        make_tone(other_sec, freqs=(174.61, 220.0, 293.66), dur=1.0)
        fp_one = fingerprint(one_sec, options=DedupOptions(ffmpeg=FFMPEG))
        fp_other = fingerprint(other_sec, options=DedupOptions(ffmpeg=FFMPEG))
        if fp_one is not None and fp_other is not None:
            score = similarity(fp_one, fp_other)
            self.assertLess(score, 0.99, f"不同调性的 1 s 音频相似度过高：{score}")

    def test_a5_segment_starts_are_in_bounds(self) -> None:
        """H3：段起点必须在 [0, total-4096]，越界会让该段永远解码失败。"""
        total = 3 * 16000
        starts = segment_starts(total, 20, (0.15, 0.5, 0.85))
        self.assertEqual(len(starts), 3)
        for start in starts:
            self.assertGreaterEqual(start, 0, f"段起点为负：{start}")
            self.assertLessEqual(
                start, total - 4096, f"段起点 {start} 越界（total={total}，窗口=4096）"
            )

    def test_a5b_segment_starts_clamped_for_short_audio(self) -> None:
        """短音频（0.5 s）按 85% 取样必须被钳到 0，不得产生负数或越界。"""
        total = 8000  # 0.5 s @16k
        starts = segment_starts(total, 20)
        self.assertTrue(all(start == 0 for start in starts), f"应全部钳到 0，实际 {starts}")

    def test_a6_two_frame_difference_does_not_raise(self) -> None:
        """行数不相等的指纹比对不因对齐问题抛异常。"""
        rows = np.zeros((5, 12), dtype=np.float32)
        rows[:, 0] = 1.0
        short = dedup_mod.Fingerprint(
            segments=[rows[:3].tolist()], valid_frames=[3]
        )
        long = dedup_mod.Fingerprint(segments=[rows.tolist()], valid_frames=[5])
        score = similarity(short, long)
        self.assertIsInstance(score, float)
        self.assertGreaterEqual(score, 0.0)
        self.assertLessEqual(score, 1.0)
        # 明确空指纹 → 0.0
        self.assertEqual(similarity(short, None), 0.0)
        self.assertEqual(similarity(None, None), 0.0)


# ================================================================== B. D1 / D2 边界


class TestD1D2Boundary(_TmpCase):
    """B 组：PRD §3.1「D1 只覆盖字节完全相同；同源不同文件一律交 D2」。"""

    @NEED_FFMPEG
    def test_b7_identical_copy_is_d1(self) -> None:
        source = self.shared("tone_25s.wav", make_tone)
        copy = self.tmp / "tone_25s_copy.wav"
        shutil.copy2(source, copy)
        items = [make_item(source), make_item(copy)]
        result = group_d1(items)
        self.assertEqual(len(result), 1, f"应聚成 1 组，实际 {len(result)}")
        self.assertEqual(len(result[0]), 2)
        for item in result[0]:
            self.assertEqual(item.tier, TIER_D1, "逐字节相同的文件必须是 D1")

    @NEED_FFMPEG
    def test_b8_transcoded_mp3_is_d2_not_d1(self) -> None:
        """同 WAV 转 320k MP3 → 内容同源但字节不同，必须是 D2。"""
        source = self.shared("tone_25s.wav", make_tone)
        mp3 = self.tmp / "tone_25s_320.mp3"
        transcode(source, mp3)

        wav_track = info_for(source, 25.0)
        mp3_track = info_for(mp3, 25.0, lossless=False, bitrate=320_000)
        options = DedupOptions(ffmpeg=FFMPEG, threshold=0.92)
        result = find_dedup_groups([wav_track, mp3_track], options)

        self.assertGreaterEqual(len(result.groups), 1, "WAV 与 320k MP3 必须被识别为重复")
        group = result.groups[0]
        tiers = {item.fmt: item.tier for item in group.items}
        wav_tier = tiers.get(".wav")
        mp3_tier = tiers.get(".mp3")
        self.assertEqual(mp3_tier, TIER_D2, f"MP3 项必须是 D2，实际 {mp3_tier}")
        self.assertIn(
            wav_tier, (TIER_D1, TIER_D2), f"WAV 项档位异常：{wav_tier}"
        )
        # 关键：字节不同绝不能判 D1
        mp3_item = [item for item in group.items if item.fmt == ".mp3"][0]
        self.assertNotEqual(mp3_item.tier, TIER_D1, "转码后的文件不得被判为 D1")

    @NEED_FFMPEG
    def test_b9_mixed_group_tier_and_mixed_map(self) -> None:
        """三件共存（原始 WAV + 复制 WAV + 320k MP3）：组档 D1，混档图含 D1/D2。"""
        source = self.shared("tone_25s.wav", make_tone)
        copy = self.tmp / "tone_25s_copy.wav"
        shutil.copy2(source, copy)
        mp3 = self.tmp / "tone_25s_320.mp3"
        transcode(source, mp3)

        tracks = [
            info_for(source, 25.0),
            info_for(copy, 25.0),
            info_for(mp3, 25.0, lossless=False, bitrate=320_000),
        ]
        result = find_dedup_groups(tracks, DedupOptions(ffmpeg=FFMPEG))
        self.assertGreaterEqual(len(result.groups), 1)
        group = max(result.groups, key=lambda grp: len(grp.items))
        self.assertEqual(group.tier, TIER_D1, f"含逐字节相同的组应为 D1，实际 {group.tier}")

        by_fmt: dict[str, list[DedupItem]] = {}
        for item in group.items:
            by_fmt.setdefault(item.fmt, []).append(item)
        self.assertEqual(len(by_fmt.get(".wav", [])), 2, "两个 WAV 应各自成行")
        self.assertEqual(len(by_fmt.get(".mp3", [])), 1)
        self.assertEqual(by_fmt[".mp3"][0].tier, TIER_D2, "MP3 行档位必须是 D2")
        self.assertIn(TIER_D1, group.mixed, f"mixed 应含 D1，实际 {group.mixed}")
        self.assertIn(TIER_D2, group.mixed, f"mixed 应含 D2，实际 {group.mixed}")


# ================================================================== C. D4 base_stem


class TestBaseStem(unittest.TestCase):
    """C 组：D4 文件名基干。正例反例都要，防假阳性。"""

    def test_c10_copy_markers_are_stripped(self) -> None:
        cases = {
            "Song - Copy": "Song",
            "Song (1)": "Song",
            "Song_1": "Song",
            "Song [1]": "Song",
            "Song (1) (2)": "Song",
            "Song - Copy (2)": "Song",
        }
        for stem, expected in cases.items():
            with self.subTest(stem=stem):
                self.assertEqual(base_stem(stem), expected, f"{stem!r} 基干应为 {expected!r}")

    def test_c10b_chinese_copy_marker(self) -> None:
        """中文副本标记：``Track 03 - 副本`` 命中（源实现支持的形式）。"""
        self.assertEqual(base_stem("Track 03 - 副本"), "Track 03")
        self.assertEqual(base_stem("Track 03 - 拷贝"), "Track 03")
        self.assertEqual(base_stem("歌曲 - 副本"), "歌曲")
        self.assertEqual(base_stem("歌曲_副本2"), "歌曲")

    def test_c10c_chinese_marker_without_separator(self) -> None:
        """设计文档正则里分隔符是**可选**的：``\\s*[-_]?\\s*(副本|拷贝)``。

        故 ``'Track 03 副本'``（纯空格分隔）也应剥成 ``'Track 03'``。
        源实现写成 ``\\s*[-_]\\s*`` —— 分隔符被改成必选，与设计文档不一致。
        """
        self.assertEqual(
            base_stem("Track 03 副本"), "Track 03",
            "纯空格分隔的中文副本标记未被剥离（设计文档其为可选分隔符）",
        )
        self.assertEqual(base_stem("歌曲 副本"), "歌曲")

    def test_c11_index_prefix_is_not_stripped(self) -> None:
        """反例（PRD Q1 明确点名）：01 序曲 与 02 序曲 基干必须不同，否则假阳性。"""
        first = base_stem("01 序曲")
        second = base_stem("02 序曲")
        self.assertNotEqual(first, second, f"序号前缀不得被归一化掉：{first!r} == {second!r}")

    def test_c11b_distinct_titles_stay_distinct(self) -> None:
        self.assertNotEqual(base_stem("Song"), base_stem("Song 2"))
        self.assertNotEqual(base_stem("Amazing Grace"), base_stem("Amazing Grace Live"))

    def test_c12_pure_marker_falls_back_to_original(self) -> None:
        """纯标记名归一化后为空 → 必须回退原值，否则所有纯标记名互相命中。"""
        for stem in ("Copy", "(1)", "[1]", "副本"):
            with self.subTest(stem=stem):
                result = base_stem(stem)
                self.assertNotEqual(result, "", f"{stem!r} 基干不得为空串")
                self.assertEqual(result, stem.strip(), f"{stem!r} 应回退为原值")

    def test_c12b_empty_stem_is_safe(self) -> None:
        self.assertEqual(base_stem(""), "")
        self.assertEqual(base_stem("   "), "   ")


# ================================================================== D. 每组至少保留 1


class TestValidateSelection(_TmpCase):
    """D 组：PRD「每组至少保留 1 个」的代码层硬约束。"""

    def _group(self, count: int, selected: list[bool], keep_index: int = 0) -> DedupGroup:
        items: list[DedupItem] = []
        for index in range(count):
            path = self.tmp / f"f{index}.flac"
            path.write_bytes(b"x" * 16)
            item = make_item(path)
            item.selected = selected[index]
            item.keep = index == keep_index
            items.append(item)
        return DedupGroup(gid=1, tier=TIER_D1, items=items)

    def test_d13_all_selected_is_rejected(self) -> None:
        group = self._group(2, [True, True])
        errors = validate_selection([group])
        self.assertTrue(errors, "全勾选必须返回错误（至少要保留 1 个）")
        self.assertTrue(any("保留" in msg for msg in errors), f"错误文案应说明保留限制：{errors}")

    def test_d14_keeper_selected_is_rejected(self) -> None:
        group = self._group(2, [True, False], keep_index=0)
        errors = validate_selection([group])
        self.assertTrue(errors, "保留项被勾选时必须返回错误")
        self.assertTrue(
            any("保留项" in msg for msg in errors), f"错误文案应指出保留项：{errors}"
        )

    def test_d15_partial_selection_passes(self) -> None:
        group = self._group(3, [False, True, True], keep_index=0)
        self.assertEqual(validate_selection([group]), [], "3 个里勾 2 个应通过校验")

    def test_d15b_no_keeper_is_rejected(self) -> None:
        group = self._group(2, [False, True], keep_index=-1)
        errors = validate_selection([group])
        self.assertTrue(any("没有指定保留项" in msg for msg in errors), f"实际：{errors}")

    def test_d15c_empty_groups_pass(self) -> None:
        self.assertEqual(validate_selection([]), [])


# ================================================================== E. CUE 聚合


class TestCueAggregation(_TmpCase):
    """E 组：CUE 分轨共享同一容器文件，整轨与分轨都不得互判重复（R5/R6）。"""

    def test_e16_cue_tracks_do_not_form_groups(self) -> None:
        container = self.tmp / "album.wav"
        make_tone(container, dur=6.0)
        cue = CueSheet(
            cue_path=self.tmp / "album.cue",
            audio_file=container.name,
            tracks=[
                CueTrack(number=1, title="第一首", start_ms=0, end_ms=3000),
                CueTrack(number=2, title="第二首", start_ms=3000, end_ms=6000),
            ],
            file_count=1,
        )
        whole = Track(path=container, cue=cue, info=AudioInfo(duration=6.0, lossless=True))
        expanded = expand_cue_tracks([whole])
        self.assertEqual(len(expanded), 2, f"多轨 CUE 应展开成 2 行，实际 {len(expanded)}")
        self.assertTrue(all(track.cue_track is not None for track in expanded))

        result = find_dedup_groups(expanded, DedupOptions(ffmpeg=FFMPEG))
        keys = {item.key for group in result.groups for item in group.items}
        self.assertEqual(
            len(keys), 0, f"同一容器文件的分轨不得成组，实际成组 key：{keys}"
        )
        self.assertEqual(
            result.groups, [], f"整轨 + 分轨不应产生任何组，实际 {len(result.groups)} 组"
        )


# ================================================================== F. 配置钳制


class TestSettingsClamp(unittest.TestCase):
    """F 组：配置读入必须钳制，非法值不得让扫描跑到不可控区间。"""

    def _settings(self, **overrides):
        """构造 Settings 并走真实钳制入口 ``_normalize_dedup()``。"""
        from seqaudio.core.config import Settings

        settings = Settings()
        for name, value in overrides.items():
            setattr(settings, name, value)
        settings._normalize_dedup()
        return settings

    def test_f17_threshold_upper_clamp(self) -> None:
        settings = self._settings(dedup_similarity_threshold=3.0)
        self.assertAlmostEqual(
            float(settings.dedup_similarity_threshold), 0.995, places=6,
            msg="阈值上界必须钳到 0.995",
        )

    def test_f17b_threshold_lower_clamp(self) -> None:
        settings = self._settings(dedup_similarity_threshold=0.1)
        self.assertAlmostEqual(
            float(settings.dedup_similarity_threshold), 0.80, places=6,
            msg="阈值下界必须钳到 0.80",
        )

    def test_f17c_threshold_garbage_falls_back(self) -> None:
        settings = self._settings(dedup_similarity_threshold="abc")
        self.assertAlmostEqual(
            float(settings.dedup_similarity_threshold), 0.92, places=6,
            msg="非数值必须回落默认 0.92",
        )

    def test_f18_empty_config_uses_defaults(self) -> None:
        from seqaudio.core.config import Settings

        settings = Settings.from_dict({})
        names = {
            "dedup_fingerprint_seconds": 20,
            "dedup_fingerprint_segments": 3,
            "dedup_similarity_threshold": 0.92,
            "dedup_cross_format": True,
            "dedup_include_suspect": False,
            "dedup_keep_rule": "quality",
        }
        for name, expected in names.items():
            with self.subTest(field=name):
                actual = getattr(settings, name)
                self.assertEqual(actual, expected, f"{name} 默认值应为 {expected}，实际 {actual}")

        # 空 dict 构造 DedupOptions 不得抛异常，且落在合理区间
        options = DedupOptions.from_settings(settings)
        self.assertGreaterEqual(options.threshold, 0.80)
        self.assertLessEqual(options.threshold, 0.995)
        self.assertGreaterEqual(options.segments, 1)
        self.assertLessEqual(options.segments, 5)
        self.assertIn(options.keep_rule, ("quality", "space", "path"))


# ================================================================== G. 依赖与路径


class TestStaticChecks(unittest.TestCase):
    """G 组：核心去重模块不得引入重依赖，也不得裸调 ffmpeg。"""

    def setUp(self) -> None:
        self.source = (ROOT / "src" / "seqaudio" / "core" / "dedup.py").read_text(
            encoding="utf-8"
        )

    def test_g19_no_heavy_optional_dependencies(self) -> None:
        for module in ("scipy", "librosa", "soundfile"):
            with self.subTest(module=module):
                pattern = re.compile(rf"^\s*(?:from|import)\s+{module}\b", re.MULTILINE)
                self.assertIsNone(
                    pattern.search(self.source),
                    f"dedup.py 不得依赖 {module}",
                )

    def test_g20_no_bare_ffmpeg_command(self) -> None:
        """允许 ``find_ffmpeg()`` 返回的绝对路径，禁止字符串字面量 "ffmpeg" 打头当命令。"""
        bare_list = re.compile(r"\[\s*[\"']ffmpeg[\"']", re.MULTILINE)
        bare_call = re.compile(
            r"subprocess\.\w+\(\s*[\"']ffmpeg[\"']", re.MULTILINE
        )
        self.assertIsNone(bare_list.search(self.source), '不得出现 ["ffmpeg", ...] 裸调用')
        self.assertIsNone(bare_call.search(self.source), "不得出现 subprocess*(“ffmpeg”, ...)")

    def test_g20b_uses_find_ffmpeg(self) -> None:
        self.assertIn("find_ffmpeg", self.source, "必须复用 authenticity.find_ffmpeg()")


# ================================================================== H. 指纹性质（性质钉死）


class TestFingerprintProperties(_TmpCase):
    """H 组：指纹算法的两条性质。不是缺陷检测，而是**回归护栏**。

    这两条断言描述的都是当前算法的**设计契约**。任何"优化指纹算法"的改动如果
    把它们弄挂，就说明动了契约本身 —— 必须显式讨论，不许静默通过。
    """

    def _tone_wav(self, path: Path, freq: float, dur: float = 6.0, sr: int = 44100) -> Path:
        """单频正弦 WAV（含轻微渐入渐出，避免边界咔哒声污染 STFT 首尾帧）。"""
        t = np.arange(int(sr * dur)) / sr
        sig = np.sin(2.0 * np.pi * freq * t) * 0.2
        fade = min(2000, t.size // 2)
        if fade > 0:
            sig[:fade] *= np.linspace(0.0, 1.0, fade)
            sig[-fade:] *= np.linspace(1.0, 0.0, fade)
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(sr)
            handle.writeframes((sig * 32767.0).astype("<i2").tobytes())
        return path

    @NEED_FFMPEG
    def test_octave_invariant(self) -> None:
        """八度不变性：440 Hz 与 880 Hz 相似度必须 >= 0.99。

        这是**期望行为，不是缺陷** —— chroma 按 pitch class 折叠，八度无关。
        钉住它是为了防止将来把相似度改成频谱级比较时静默破坏跨格式命中率。

        副作用（已知且被接受）：同调不同八度的两段音乐会被判为完全相同 ——
        这是「内容指纹 > 标签 > 文件名」这一优先级带来的固有代价，跨码率/跨格式
        的召回率正是靠这条性质换来的。
        """
        low = self._tone_wav(self.tmp / "a4_440.wav", 440.0)
        high = self._tone_wav(self.tmp / "a5_880.wav", 880.0)

        fp_low = fingerprint(low, options=DedupOptions(ffmpeg=FFMPEG))
        fp_high = fingerprint(high, options=DedupOptions(ffmpeg=FFMPEG))
        self.assertIsNotNone(fp_low, "440 Hz 纯音应能产出指纹")
        self.assertIsNotNone(fp_high, "880 Hz 纯音应能产出指纹")
        assert fp_low is not None and fp_high is not None

        score = similarity(fp_low, fp_high)
        self.assertGreaterEqual(
            score,
            0.99,
            f"八度不变性被破坏：A4(440Hz) vs A5(880Hz) 相似度 {score:.4f} < 0.99。"
            " chroma 按 pitch class 折叠，八度必须无影响；若这条挂了说明算法已改为"
            "频谱级比较，跨格式/跨码率命中率会同步崩塌。",
        )

    @NEED_FFMPEG
    def test_different_melody_not_merged(self) -> None:
        """不同旋律不得被判同曲：相似度必须 < 0.92（AC-4「D2 误报 = 0」）。

        两条旋律音高集合高度重叠（都落在 C 大调音阶内），仅**时序**不同。
        这是对 D2 最严苛的误报测试：如果指纹对时序不敏感，两者会被合并。
        """
        sequence_a = "CDEFGABAGFEDC"
        sequence_b = "CEGAGECEGAGEC"
        note_hz = {
            "C": 261.63,
            "D": 293.66,
            "E": 329.63,
            "F": 349.23,
            "G": 392.00,
            "A": 440.00,
            "B": 493.88,
        }
        first = self._melody_wav(self.tmp / "melody_a.wav", sequence_a, note_hz)
        second = self._melody_wav(self.tmp / "melody_b.wav", sequence_b, note_hz)

        fp_first = fingerprint(first, options=DedupOptions(ffmpeg=FFMPEG))
        fp_second = fingerprint(second, options=DedupOptions(ffmpeg=FFMPEG))
        self.assertIsNotNone(fp_first, "旋律 A 应能产出指纹")
        self.assertIsNotNone(fp_second, "旋律 B 应能产出指纹")
        assert fp_first is not None and fp_second is not None

        score = similarity(fp_first, fp_second)
        self.assertLess(
            score,
            0.92,
            f"D2 误报：两条不同旋律被判为同曲，相似度 {score:.4f} >= 0.92 阈值。"
            f" 这会导致用户在两首不同的歌之间被建议删除其一。",
        )

    def _melody_wav(
        self,
        path: Path,
        sequence: str,
        note_hz: dict[str, float],
        note_seconds: float = 0.5,
        sr: int = 44100,
    ) -> Path:
        """按音符序列拼一段旋律，每个音符带 2000 采样淡入淡出（防拼接爆音）。"""
        chunks: list[np.ndarray] = []
        for symbol in sequence:
            freq = note_hz[symbol]
            t = np.arange(int(sr * note_seconds)) / sr
            note = np.sin(2.0 * np.pi * freq * t) * 0.2
            fade = min(2000, t.size // 4)
            if fade > 0:
                note[:fade] *= np.linspace(0.0, 1.0, fade)
                note[-fade:] *= np.linspace(1.0, 0.0, fade)
            chunks.append(note)
        sig = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float64)
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(sr)
            handle.writeframes((sig * 32767.0).astype("<i2").tobytes())
        return path


# ================================================================== 报告用入口


if __name__ == "__main__":
    unittest.main(verbosity=2)
