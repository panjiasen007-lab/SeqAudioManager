"""一键歌曲去重：五档递进判定（D0 AcoustID 指纹 / D1 字节哈希 / D2 内容指纹 /
D3 标签 / D4 文件名）。D0 需用户自备 fpcalc 且显式开启，默认不参与。

为什么单独建一个模块而不是扩展 ``health.find_duplicates()``
-----------------------------------------------------------
体检里的查重是**只读线索**（``DuplicateGroup`` 只用来展示），它按文件大小分组后
做首/中/尾抽样哈希，判据强度最高但覆盖面只到「字节完全相同」。而一键去重要做
的是「发现 → 归组 → 由人决定 → 可还原地清理」，需要跨码率/跨格式的内容判据、
需要能改的保留策略、需要给 UI 足够的数据（置信度、判定依据、可释放字节）。
把这两种职责塞进一个函数，会让 v1.8.2 已验收的体检行为承担回归风险。
因此：``core/health.py`` **一行不改**，这里只 import 它的两个纯函数
``_quick_digest`` / ``_normal``。

为什么是分档而不是一个相似度分数
--------------------------------
用户要的是「哪些文件其实是同一首歌」，但「同一首歌」有五种可信度完全不同的
证据：字节同一（可确定）→ 解码内容同源（高可信）→ 标签同名（可能只是同名不同
版本）→ 文件名相似（可能完全是两首歌）。把它们压成一个分数会让 UI 失去分级
默认行为（强判默认勾选、弱判默认不选），所以这里保留分档，置信度只在档内比较。
D0（AcoustID 同一个 recording，跨码率也能命中）是可选的第 5 档，由调用方注入
指纹结果才启用 —— 它要联网、要外部 fpcalc，不能作为默认路径的一部分。

三条不可协商的硬约束（违反即产生「空 == 空」批量误删）
-----------------------------------------------------
H1  ``similarity()`` 只统计**双方都有能量**的帧/段；有效段数为 0 时返回 ``0.0``，
    **绝不返回 1.0** —— 两个静音文件（或两个解码失败的文件）余弦相似度天然是
    1.0，若照此判定，用户一键清理就会把整批静音/损坏文件当成重复项删掉。
H2  ``fingerprint()`` 解码样本数 < ``N_FFT`` 时返回 ``None``：空不得等于空。
H3  段间比对按 ``min(len(A), len(B))`` 对齐（不同编码器尾部补零量不等）；段起点
    必须 ``clamp(int(ratio * total), 0, total - n_fft)``，否则 85% 段在短音频上
    直接越界。

外部依赖只有一个：``ffmpeg`` 子进程 + ``numpy``。刻意**不**引入 librosa /
soundfile / scipy —— librosa 会把整个包体撑大且自带 scipy 依赖，而这里需要的
只是一次 STFT 和 12 桶折叠。
"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
import os
import re
import subprocess
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import numpy as np

from . import paths
from .authenticity import _probe_duration, find_ffmpeg
from .health import _normal, _quick_digest
from .model import Track
from .quarantine import human_size

log = logging.getLogger(__name__)

# ---------------------------------------------------------------- 常量

#: 指纹算法版本。任何影响 ``Fingerprint.segments`` 数值的改动（窗长/跳长/频率范围/
#: 聚合帧数/采样率）都必须 +1，否则旧缓存会被新参数误用，相似度全错。
DEDUP_ALGO_VERSION = "cd1"

#: 指纹解码参数：16 kHz 足够覆盖到 2 kHz 以内的音高类别，且解码量只有 44.1k 的 1/3
FINGERPRINT_SR = 16_000
N_FFT = 4096
HOP = 2048
#: 参与折叠的频率范围（避开 DC 直流与超高频噪声）
FMIN_HZ, FMAX_HZ = 55.0, 2000.0
#: 每段聚合的帧数（16 kHz / hop 2048 下约 1 秒）
AGG_FRAMES = 8
#: 采样位置比例：前奏后 / 中段 / 尾段前，三段取中位数以抵抗淡入淡出与掌声
SEGMENT_RATIOS = (0.15, 0.50, 0.85)

DEFAULT_THRESHOLD = 0.92

#: D0 档置信度定 1.0：AcoustID 判定「同一录音」是音轨级证据，跨码率/跨格式
#: 都能命中，比 D1 的字节哈希更强 —— 字节相同只能是同源，而同源未必字节相同。
D0_CONF = 1.0
#: 各档置信度（实测同源 1.0000 / 异曲 0.0008，D2 不给 0.99 是因为翻唱/采样同
#: 一 loop 理论上仍可命中）
D1_CONF = 0.99
D2_MAX_CONF = 0.98
D3_MAX_CONF = 0.85
D4_MAX_CONF = 0.60

#: D3 时长门（秒）。live/remaster 时长差异常在 1~2 s，超过 3 s 基本是不同录音
D3_DURATION_GATE = 3.0
#: D4 时长加分门（秒）：仅加分，不作否决
D4_DURATION_GATE = 1.0

#: 档位标识与强弱序（前者强）
TIER_D0 = "D0"
TIER_D1 = "D1"
TIER_D2 = "D2"
TIER_D3 = "D3"
TIER_D4 = "D4"
TIER_ORDER: tuple[str, ...] = (TIER_D0, TIER_D1, TIER_D2, TIER_D3, TIER_D4)

#: DSD 规格折算（DSD 没有 bit_depth/sample_rate 语义，按 1bit × 位率比较）
DSD_FOLD: dict[str, tuple[int, int]] = {
    "DSD64": (1, 2_822_400),
    "DSD128": (1, 5_644_800),
    "DSD256": (1, 11_289_600),
    "DSD512": (1, 22_579_200),
}

#: 尾部副本标记：``Song - Copy``、``Song 副本``、``Song (2)``、``Song [1]``、``Song_2``
#:
#: 分隔符 ``[-_]?`` 是**可选**的 —— 中文曲库里「歌名 副本」（纯空格）比
#: 「歌名 - 副本」常见得多，若把分隔符写成必选，这类标记会整批漏剥。
#:
#: 已知取舍：「River Copy」这种**原名自带 Copy** 的歌也会被剥成「River」。
#: 这发生在 D4 档（默认隐藏、默认不勾选），用户看不到也不会被误删，
#: 因此宁可多剥 —— D4 的价值在于把「歌名 副本」这类高置信残留拎出来，
#: 而不是在边缘命名上追求零误报。
CASE_MARK = re.compile(
    r"(?i)(\s*[-_]?\s*(copy|副本|拷贝)\s*\d*|\s*\(\s*\d+\s*\)|\s*\[\s*\d+\s*\]|\s*_\d+)\s*$"
)

#: 保留策略白名单（非法值一律回落 quality，避免配置文件手改后行为不可预期）
KEEP_RULES: tuple[str, ...] = ("quality", "space", "path")

#: 判定"非零能量"的阈值。chroma 已逐行 L2 归一化，全零行 = 静音帧
_EPS = 1e-6

#: 单次 STFT 批处理的帧数上限（60 s 段约 468 帧，分块后内存峰值恒定）
CHROMA_CHUNK = 256

#: 四阶段标识。core 只吐机器键，中文文案由 ``ui/worker.py`` 走 i18n 翻译
PHASE_BUILD = "build"
PHASE_HASH = "hash"
PHASE_FINGERPRINT = "fingerprint"
PHASE_META = "meta"

__all__ = [
    "DEDUP_ALGO_VERSION",
    "FINGERPRINT_SR",
    "N_FFT",
    "HOP",
    "SEGMENT_RATIOS",
    "DEFAULT_THRESHOLD",
    "D0_CONF",
    "D1_CONF",
    "D2_MAX_CONF",
    "D3_MAX_CONF",
    "D4_MAX_CONF",
    "D3_DURATION_GATE",
    "D4_DURATION_GATE",
    "TIER_D0",
    "TIER_D1",
    "TIER_D2",
    "TIER_D3",
    "TIER_D4",
    "TIER_ORDER",
    "KEEP_RULES",
    "PHASE_BUILD",
    "PHASE_HASH",
    "PHASE_FINGERPRINT",
    "PHASE_META",
    "Fingerprint",
    "DedupItem",
    "DedupGroup",
    "DedupOptions",
    "DedupResult",
    "FingerprintCache",
    "group_d0",
    "DedupEngine",
    "decode_mono",
    "chroma",
    "segment_starts",
    "segment_similarity",
    "similarity",
    "fingerprint",
    "base_stem",
    "build_items",
    "group_d1",
    "cluster_d2",
    "group_d3",
    "group_d4",
    "combine",
    "keep_index",
    "pick_keeper",
    "validate_selection",
    "selected_paths",
    "export_groups_csv",
    "find_dedup_groups",
]


# ---------------------------------------------------------------- 数据结构


@dataclass
class Fingerprint:
    """一首曲目的内容指纹（也是缓存单元）。

    ``segments`` 存的是**逐帧 L2 归一化 → 8 帧聚合 → 再归一化**后的矩阵，因此
    两行点积即余弦，比对时不需要再算模长。
    ``valid_frames`` 是每段的非零能量行数：0 表示该段静音或解码失败，比对时必须
    整段跳过（H1）。两者长度必须相等，否则视为结构损坏。
    """

    algo: str = DEDUP_ALGO_VERSION
    seg_seconds: int = 20
    segments: list[list[list[float]]] = field(default_factory=list)
    valid_frames: list[int] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """投影成可 JSON 序列化的字典（就是缓存文件的正文）。

        ``algo`` 与 ``seg_seconds`` 必须一起存：缓存键里虽然也有版本号，但读回来
        仍要校验一遍 —— 缓存文件可能被旧版本程序或手工改过。
        """
        return {
            "algo": self.algo,
            "seg_seconds": self.seg_seconds,
            "segments": self.segments,
            "valid_frames": self.valid_frames,
        }

    @classmethod
    def from_dict(cls, data: Any) -> Optional["Fingerprint"]:
        """从缓存 JSON 还原。结构不对一律返回 ``None``（缓存损坏不得阻断扫描）。"""
        if not isinstance(data, dict):
            return None
        algo = data.get("algo")
        seg_seconds = data.get("seg_seconds")
        raw_segments = data.get("segments")
        raw_valid = data.get("valid_frames")
        if not isinstance(algo, str) or not isinstance(raw_segments, list):
            return None
        if not isinstance(raw_valid, list) or len(raw_valid) != len(raw_segments):
            return None
        try:
            seg_seconds = int(seg_seconds)
        except (TypeError, ValueError):
            return None
        if seg_seconds <= 0:
            return None
        segments: list[list[list[float]]] = []
        valid: list[int] = []
        for index, rows in enumerate(raw_segments):
            if not isinstance(rows, list):
                return None
            matrix: list[list[float]] = []
            for row in rows:
                if not isinstance(row, list) or len(row) != 12:
                    return None
                try:
                    matrix.append([float(value) for value in row])
                except (TypeError, ValueError):
                    return None
            try:
                valid.append(max(0, int(raw_valid[index])))
            except (TypeError, ValueError):
                return None
            segments.append(matrix)
        return cls(algo=algo, seg_seconds=seg_seconds, segments=segments, valid_frames=valid)

    def is_empty(self) -> bool:
        """所有段都没有有效帧 = 这份指纹不可用于比对（H1 的前置条件）。"""
        return not any(count > 0 for count in self.valid_frames)


@dataclass
class DedupItem:
    """比较节点（同时也是 UI 表格的一行）。

    ``key`` 是 ``str(path.resolve()).lower()``：CUE 分轨共享同一容器文件，按 key
    聚合后天然是同一个节点（R5/R6），不需要额外的"别跨同 path 成组"检查。
    """

    key: str
    track: Track
    members: list[Track] = field(default_factory=list)
    #: 空串 = 尚未被任何档位判定（内部中间态）。所有档位判定跑完后必然落在
    #: D0–D4，不会带着空档位进入 UI。
    tier: str = ""
    confidence: float = 0.0
    evidence: str = ""
    fingerprint: Optional[Fingerprint] = None
    keep: bool = False
    selected: bool = False

    # ---- 展示辅助 ----
    @property
    def path(self) -> Path:
        """容器文件的路径（同 path 的分轨共享同一个文件）。"""
        return self.track.path

    @property
    def size(self) -> int:
        """文件字节数；``stat`` 失败（已被删/无权限）返回 0。

        不能抛：去重列表可能停留很久，期间用户在资源管理器里删了文件是常态，
        一抛就让「可释放空间」的统计整个挂掉。
        """
        try:
            return self.path.stat().st_size
        except OSError:
            return 0

    @property
    def duration(self) -> float:
        """时长（秒）；未知时返回 0.0。

        下游的时长门要区分「0 = 不知道」和「真的 0 秒」，所以这里只做缺省归一，
        不替调用方判断。
        """
        return float(self.track.info.duration or 0.0)

    @property
    def fmt(self) -> str:
        """格式（小写扩展名，含点，如 ``.flac``）。用作「是否跨格式」的判据。"""
        return self.path.suffix.lower()

    @property
    def is_lossless(self) -> bool:
        """是否无损格式。保留策略的第一优先级，比规格与码率都靠前。"""
        return bool(self.track.info.lossless)

    @property
    def album_line(self) -> str:
        """``专辑 · 年份`` 的单行摘要；两者都缺时给破折号。

        空串会让表格单元格看起来像「还没加载」，破折号明确表达「确实没有」。
        """
        album = self.track.album or ""
        date = (self.track.working.date or self.track.original.date or "").strip()
        parts = [part for part in (album, date[:4]) if part]
        return " · ".join(parts) or "—"

    @property
    def title(self) -> str:
        """显示用标题：优先标签歌名，没有则退化成文件名（去扩展名）。

        大量未整理的文件根本没有标签，直接显示空行会让用户无法辨认是哪首。
        """
        return self.track.title or self.path.stem


@dataclass
class DedupGroup:
    """一组重复项。``items`` 长度 >= 2，且 ``key`` 两两不同（R6）。"""

    gid: int = 0
    tier: str = TIER_D1
    items: list[DedupItem] = field(default_factory=list)
    detail: str = ""
    wasted_bytes: int = 0
    mixed: dict[str, int] = field(default_factory=dict)

    @property
    def keep_item(self) -> Optional[DedupItem]:
        """被判定为「保留」的那一项；没有则 ``None``（判定未落定）。"""
        for item in self.items:
            if item.keep:
                return item
        return None

    @property
    def selected_items(self) -> list[DedupItem]:
        """当前被勾选（将被删除/隔离）的项。"""
        return [item for item in self.items if item.selected]

    @property
    def reclaimable_bytes(self) -> int:
        """按**当前勾选**实算可释放字节（用户取消勾选后数字要跟着变）。"""
        return sum(item.size for item in self.selected_items)

    @property
    def is_strong(self) -> bool:
        """是否强证据组（D0 同一录音 / D1 完全相同 / D2 指纹高相似）。

        UI 用它决定默认勾选策略：强证据组默认勾选待删，弱证据组默认不勾 —— 
        让用户在「几乎肯定」的组上少点几次，在「可能有误」的组上多看一眼。
        """
        return self.tier in (TIER_D0, TIER_D1, TIER_D2)

    @property
    def formats(self) -> set[str]:
        """该组涉及的全部格式集合（用于标注「跨格式同源」）。"""
        return {item.fmt for item in self.items}


@dataclass
class DedupOptions:
    """去重参数。全部来自 ``Settings``，UI 不直接构造数字。"""

    segments: int = 3
    seg_seconds: int = 20
    threshold: float = DEFAULT_THRESHOLD
    cross_format: bool = True
    include_suspect: bool = False
    keep_rule: str = "quality"
    workers: int = 4
    ffmpeg: Optional[str] = None
    #: D0 档（AcoustID 指纹）：默认关。它每首要多花 1~3 秒调 fpcalc，万级曲库
    #: 等于几小时，而且依赖用户自备的 fpcalc 与 API key —— 让「快速扫一眼有没有
    #: 重复」的用户默认等几小时，会直接把这个功能劝退。
    include_acoustid: bool = False

    @classmethod
    def from_settings(cls, settings: Any) -> "DedupOptions":
        """从 ``Settings`` 构造。字段缺失时用 dataclass 默认值，不抛异常。"""

        def get(name: str, fallback: Any) -> Any:
            """取设置字段；缺失或为 ``None`` 时回退到默认值。

            专门把 ``None`` 和「没这个字段」当成同一件事：旧版配置文件反序列化
            出来的字段可能是 ``None``，直接 ``int(None)`` 会崩在启动路径上。
            """
            value = getattr(settings, name, fallback)
            return fallback if value is None else value

        keep_rule = str(get("dedup_keep_rule", "quality"))
        if keep_rule not in KEEP_RULES:
            keep_rule = "quality"
        return cls(
            segments=max(1, min(5, int(get("dedup_fingerprint_segments", 3)))),
            seg_seconds=max(5, min(60, int(get("dedup_fingerprint_seconds", 20)))),
            threshold=max(0.80, min(0.995, float(get("dedup_similarity_threshold", 0.92)))),
            cross_format=bool(get("dedup_cross_format", True)),
            include_suspect=bool(get("dedup_include_suspect", False)),
            keep_rule=keep_rule,
            workers=max(2, int(get("concurrency", 4) or 4)),
            ffmpeg=find_ffmpeg(),
            include_acoustid=bool(get("dedup_include_acoustid", False)),
        )


@dataclass
class DedupResult:
    groups: list[DedupGroup] = field(default_factory=list)
    scanned: int = 0
    unreadable: int = 0
    ffmpeg_missing: bool = False
    cancelled: bool = False
    elapsed: float = 0.0

    @property
    def total_wasted(self) -> int:
        """全部组按「组内除保留项之外」统计的浪费字节。

        与 ``reclaimable`` 的区别：这个是「理论上能省多少」，不随用户勾选变化，
        用于报告里说明这次扫描发现了多少冗余。
        """
        return sum(group.wasted_bytes for group in self.groups)

    @property
    def reclaimable(self) -> int:
        """按用户**当前勾选**实算的可释放字节。

        与 ``total_wasted`` 分开是必需的：用户取消勾选后，删除确认框里的数字必须
        跟着变，否则会出现「说省 3 GB，实际只删了 1 GB」。
        """
        return sum(group.reclaimable_bytes for group in self.groups)

    @property
    def strong_groups(self) -> list[DedupGroup]:
        """只取强证据组（D0/D1/D2）。UI 的「仅显示高置信」开关用它。"""
        return [group for group in self.groups if group.is_strong]


# ---------------------------------------------------------------- 解码与指纹


def decode_mono(path: Path, ffmpeg: str, start: float, seconds: float) -> Optional[np.ndarray]:
    """解码一段音频为 16 kHz 单声道 float32（s16le → /32768）。

    失败（超时 / 非零退出 / 空输出 / 样本不足 ``N_FFT``）一律返回 ``None``：
    调用方据此把该段标为无效，**不会**拿一段空 PCM 去算 chroma —— 空 PCM 的
    chroma 全零，会让两个损坏文件互相"完全相似"（H2）。
    """
    if not ffmpeg:
        return None
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, start):.3f}",
        "-t",
        f"{seconds:.3f}",
        "-i",
        str(path),
        "-map",
        "0:a:0",
        "-ac",
        "1",
        "-ar",
        str(FINGERPRINT_SR),
        "-f",
        "s16le",
        "-",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    samples = np.frombuffer(proc.stdout, dtype="<i2")
    if samples.size < N_FFT:
        return None
    return samples.astype(np.float32) / 32768.0


def chroma(pcm: np.ndarray) -> np.ndarray:
    """PCM → ``(M, 12)`` chroma 矩阵：STFT → 折叠到半音类 → 逐帧归一化 → 8 帧聚合。

    整段静音时返回的是**全零行矩阵**而不是空矩阵：段位置与段数要保持对齐，
    「这一段没内容」的信息由 ``Fingerprint.valid_frames`` 携带。
    """
    if pcm.size < N_FFT:
        return np.zeros((0, 12), dtype=np.float32)

    window = np.hanning(N_FFT).astype(np.float32)
    frame_count = (pcm.size - N_FFT) // HOP + 1
    if frame_count <= 0:
        return np.zeros((0, 12), dtype=np.float32)

    freqs = np.fft.rfftfreq(N_FFT, 1.0 / FINGERPRINT_SR)
    keep = np.where((freqs > FMIN_HZ) & (freqs < FMAX_HZ))[0]
    if keep.size == 0:
        return np.zeros((0, 12), dtype=np.float32)

    # 频率 → MIDI 音高 → 半音类 0..11。1e-9 防止 log2(0)
    with np.errstate(divide="ignore", invalid="ignore"):
        midi = 69.0 + 12.0 * np.log2(np.maximum(freqs[keep], 1e-9) / 440.0)
    pitch_class = np.mod(np.round(np.where(np.isfinite(midi), midi, 0.0)).astype(np.int64), 12)

    # 预建 one-hot 矩阵：折叠即一次矩阵乘，避免"逐帧 × 12 桶"的双层循环
    onehot = np.zeros((keep.size, 12), dtype=np.float32)
    onehot[np.arange(keep.size), pitch_class] = 1.0

    frames = np.empty((frame_count, 12), dtype=np.float32)
    step = np.arange(N_FFT)
    for start in range(0, frame_count, CHROMA_CHUNK):
        stop = min(start + CHROMA_CHUNK, frame_count)
        offsets = np.arange(start, stop)[:, None] * HOP + step[None, :]
        blocks = pcm[offsets] * window
        magnitude = np.abs(np.fft.rfft(blocks, axis=1))[:, keep]
        frames[start:stop] = magnitude @ onehot

    # 逐帧 L2 归一化：消除整体响度 / 增益差异，只留音高结构。静音帧归一化后留 0 行
    norms = np.linalg.norm(frames, axis=1, keepdims=True)
    frames = frames / np.maximum(norms, 1e-9)

    usable = (frame_count // AGG_FRAMES) * AGG_FRAMES
    if usable == 0:
        return frames
    pooled = frames[:usable].reshape(-1, AGG_FRAMES, 12).mean(axis=1)
    pooled_norms = np.linalg.norm(pooled, axis=1, keepdims=True)
    return pooled / np.maximum(pooled_norms, 1e-9)


def segment_ratios(count: int) -> tuple[float, ...]:
    """取 ``count`` 个采样比例。超出内置三段时按等距扩展（配置上限 5 段）。"""
    count = max(1, int(count))
    if count <= len(SEGMENT_RATIOS):
        return SEGMENT_RATIOS[:count]
    step = 0.70 / (count - 1)
    return tuple(round(0.15 + index * step, 4) for index in range(count))


def segment_starts(
    total_samples: int,
    seconds: float,
    ratios: Iterable[float] = SEGMENT_RATIOS,
) -> list[int]:
    """按比例算段起点（样本数），带越界钳制（H3）。

    钳制是必须的：0.5 s 音频按 85% 取样会直接超出文件末尾，ffmpeg 会吐空流，
    该段就永远被判成"解码失败"，短音频的 D2 判定全部失效。
    """
    window = int(FINGERPRINT_SR * max(1.0, float(seconds)))
    total = max(0, int(total_samples))
    upper = max(0, total - window)
    return [max(0, min(int(ratio * total), upper)) for ratio in ratios]


def segment_similarity(a: Any, b: Any) -> float:
    """单段对角余弦（不搜偏移）。H1 + H3 都在这里生效。

    ``n = min(len(a), len(b))``：不同编码器尾部补零帧数不等，按最短对齐；
    仅保留**双方都有能量**的行，一帧都没剩就返回 ``0.0`` —— 该段无效。
    """
    left = np.asarray(a, dtype=np.float32)
    right = np.asarray(b, dtype=np.float32)
    if left.size == 0 or right.size == 0:
        return 0.0
    if left.ndim != 2 or right.ndim != 2:
        return 0.0
    n = min(len(left), len(right))
    if n <= 0:
        return 0.0
    left, right = left[:n], right[:n]
    energy = (np.abs(left).sum(axis=1) > _EPS) & (np.abs(right).sum(axis=1) > _EPS)
    if not energy.any():
        return 0.0
    dots = np.sum(left[energy] * right[energy], axis=1)
    return float(np.clip(dots.mean(), 0.0, 1.0))


def _segment_pairs(
    fa: Fingerprint, fb: Fingerprint
) -> list[tuple[Any, Any]]:
    """取出两两"都有有效帧"的段对。段数不等时按最短对齐。"""
    total = min(len(fa.segments), len(fb.segments))
    pairs: list[tuple[Any, Any]] = []
    for index in range(total):
        if fa.valid_frames[index] <= 0 or fb.valid_frames[index] <= 0:
            continue
        pairs.append((fa.segments[index], fb.segments[index]))
    return pairs


def similarity(fa: Optional[Fingerprint], fb: Optional[Fingerprint]) -> float:
    """两首曲目的内容相似度（三段取**中位数**）。

    取中位数而不是均值：单段可能被前奏静音、掌声、淡出污染，三段里两段可靠
    即成立。有效段数为 0（全是静音/解码失败）时返回 ``0.0`` —— 这是 H1 的
    底线，**绝不允许**走到"空 == 空 → 1.0"。
    """
    if fa is None or fb is None:
        return 0.0
    if fa.is_empty() or fb.is_empty():
        return 0.0
    scores = [
        segment_similarity(left, right) for left, right in _segment_pairs(fa, fb)
    ]
    # 0.0 的段无信息量（双方都没能量或被噪声拉平），剔除后不参与中位数
    valid = [score for score in scores if score > 0.0]
    if not valid:
        return 0.0
    return float(np.median(valid))


def fingerprint(
    path: Path,
    info: Any = None,
    options: Optional[DedupOptions] = None,
    cache: Optional["FingerprintCache"] = None,
) -> Optional[Fingerprint]:
    """解码 3 段 → chroma → 组装 ``Fingerprint``。任一段成功即返回，全失败返回 ``None``。

    总时长 < 0.5 s 直接 ``None``：短于此的文件连一个 ``N_FFT`` 窗都凑不满，
    让它进入 D2 只会制造"空 == 空"的机会（H2）。
    """
    opts = options or DedupOptions(ffmpeg=find_ffmpeg())
    store = cache if cache is not None else _default_cache()
    if store is not None:
        cached = store.get(path, opts)
        if cached is not None:
            return cached

    duration = float(getattr(info, "duration", 0.0) or 0.0)
    if duration <= 0.0 and opts.ffmpeg:
        # ``info`` 可能缺失（测试/直接调用）或探测失败（0），这会让我们算不出
        # 段起点。宁可多花一次 ffmpeg -i 也要算出真实时长，否则整首被静默跳过。
        duration = _probe_duration(opts.ffmpeg, Path(path))
    if duration < 0.5 or not opts.ffmpeg:
        return None

    total_samples = int(duration * FINGERPRINT_SR)
    ratios = segment_ratios(opts.segments)
    starts = segment_starts(total_samples, opts.seg_seconds, ratios)

    segments: list[list[list[float]]] = []
    valid_frames: list[int] = []
    decoded_any = False
    for start in starts:
        pcm = decode_mono(path, opts.ffmpeg, start / FINGERPRINT_SR, opts.seg_seconds)
        if pcm is None:
            # 单段失败不放弃整首：另外两段可能完好，段级中位数本来就为这种情况设计
            segments.append([])
            valid_frames.append(0)
            continue
        decoded_any = True
        matrix = chroma(pcm)
        rows = matrix.astype(np.float32)
        energy = np.abs(rows).sum(axis=1) > _EPS if rows.size else np.zeros(0, dtype=bool)
        valid_frames.append(int(energy.sum()))
        segments.append(rows.tolist())

    if not decoded_any:
        return None
    result = Fingerprint(
        algo=DEDUP_ALGO_VERSION,
        seg_seconds=opts.seg_seconds,
        segments=segments,
        valid_frames=valid_frames,
    )
    if store is not None:
        store.put(path, result)
    return result


# ---------------------------------------------------------------- 指纹缓存

_default_store: Optional["FingerprintCache"] = None


def _default_cache() -> Optional["FingerprintCache"]:
    """模块级默认缓存（惰性创建，目录不可写时返回 ``None`` 即退化为不缓存）。"""
    global _default_store
    if _default_store is None:
        try:
            _default_store = FingerprintCache()
        except OSError as exc:  # 缓存目录不可写不能阻断扫描，退化成不缓存
            log.warning("指纹缓存目录不可用，本次扫描不缓存：%s", exc)
            return None
    return _default_store


class FingerprintCache:
    """指纹缓存：``cache/dedup/<sha1>.json``。

    键含``DEDUP_ALGO_VERSION``：算法或参数一变，旧指纹整体失效（否则旧的
    8 帧聚合结果会被新的 4 帧参数误用，相似度全错）。任何读写失败都静默降级为
    「未命中」，缓存坏了最多多花一次解码时间，绝不能阻断扫描。
    """

    def __init__(self, root: Optional[Path] = None):
        """建缓存目录（不存在则创建）。

        ``mkdir(exist_ok=True)`` 而不是判存在再建：多线程/多实例同时启动时判存在
        再建会撞上竞态。目录建不出来也不抛 —— 后续读写会走「静默未命中」分支。
        """
        self.root = Path(root) if root is not None else (paths.cache_dir() / "dedup")
        self.root.mkdir(parents=True, exist_ok=True)

    # ---- 键
    def _key(self, path: Path, opts: DedupOptions) -> Optional[str]:
        """算缓存键：``sha1(算法版本|绝对路径|文件大小|mtime_ns)``。

        四个要素缺一不可：

        * 算法版本 —— 指纹算法或参数一变，旧结果就必须作废；
        * 绝对路径 —— 同内容的两个文件应各自缓存（否则 A 的指纹会被 B 复用）；
        * 大小 + ``mtime_ns`` —— 文件被替换/重新编码后 ``mtime`` 必变，这是最廉价
          的失效判据（不用读内容）。

        ``stat`` 失败返回 ``None``，调用方按「未命中」处理。
        """
        try:
            stat = path.stat()
        except OSError:
            return None
        material = (
            f"{DEDUP_ALGO_VERSION}|{os.path.abspath(str(path))}|{stat.st_size}|{stat.st_mtime_ns}"
        )
        return hashlib.sha1(material.encode("utf-8")).hexdigest()

    def _file(self, target: Any) -> Optional[Path]:
        """把 ``Path`` 或任意带 ``.path`` 属性的对象（``DedupItem``/``Track``）
        统一取成 ``Path``。

        传进来的可能是字符串、``Path``、也可能是 dataclass —— 用 ``getattr`` 取
        ``.path`` 再 ``Path()`` 转换，转换失败返回 ``None`` 而不是抛。
        """
        path = getattr(target, "path", target)
        try:
            return Path(path)
        except TypeError:
            return None

    # ---- 读写
    def get(self, target: Any, opts: Optional[DedupOptions] = None) -> Optional[Fingerprint]:
        """``target`` 可以是 ``Path`` 或 ``DedupItem``。未命中/损坏一律 ``None``。"""
        opts = opts or DedupOptions()
        path = self._file(target)
        if path is None:
            return None
        key = self._key(path, opts)
        if key is None:
            return None
        cache_file = self.root / f"{key}.json"
        try:
            data = json.loads(cache_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return None
        fp = Fingerprint.from_dict(data)
        if fp is None:
            return None
        # 算法版本 / 段长不匹配 → 视为未命中并重算
        if fp.algo != DEDUP_ALGO_VERSION or fp.seg_seconds != opts.seg_seconds:
            return None
        return fp

    def put(self, target: Any, fp: Fingerprint, opts: Optional[DedupOptions] = None) -> None:
        """写缓存：先写 ``.tmp`` 再 ``os.replace`` 原子替换。

        不用 ``write_text`` 直接覆盖：扫描可能被中途取消或崩溃，直接覆盖会留下
        半个 JSON —— 下次读它必解析失败，等于把已有缓存也一起毁了。
        ``os.replace`` 在同一文件系统上是原子的。

        任何 ``OSError`` 只记 debug 日志：缓存是纯优化，写不进去不该影响扫描。
        """
        opts = opts or DedupOptions()
        path = self._file(target)
        if path is None or fp is None:
            return
        key = self._key(path, opts)
        if key is None:
            return
        cache_file = self.root / f"{key}.json"
        try:
            tmp = cache_file.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(fp.to_dict(), ensure_ascii=False), encoding="utf-8"
            )
            os.replace(tmp, cache_file)
        except OSError as exc:
            log.debug("写指纹缓存失败（忽略）：%s", exc)

    def clear(self) -> int:
        """清空缓存，返回删除的文件数。"""
        removed = 0
        try:
            for item in self.root.glob("*.json"):
                try:
                    item.unlink()
                    removed += 1
                except OSError:
                    continue
        except OSError:
            return removed
        return removed


# ---------------------------------------------------------------- 文件名基干（D4）


def base_stem(stem: str) -> str:
    """反复剥掉尾部副本标记，最多 4 轮（覆盖 ``Song - Copy (2)``）。

    为什么不用「``_normal()`` + ``SequenceMatcher >= 0.90``」（PRD 原方案）：
    实测 ``'Song - Copy'`` vs ``'Song'`` 只有 0.778 → **漏报**，而
    ``'01 序曲'`` vs ``'02 序曲'`` 高达 0.875 → **假阳性**。相似度对"多了几个
    字符"不敏感，对"序号不同"却太宽容，方向正好相反。

    剥空则回退原值：``'Copy'`` 这种纯标记文件名归一化后是空串，如果不回退，
    所有纯标记文件名会互相命中。
    """
    text = (stem or "").strip()
    if not text:
        return stem or ""
    current = text
    for _ in range(4):
        stripped = CASE_MARK.sub("", current).strip()
        if stripped == current:
            break
        current = stripped
    return current or text


# ---------------------------------------------------------------- 保留策略


def _stat_mtime_ns(path: Path) -> int:
    """取文件修改时间的纳秒值；``stat`` 失败返回 0。

    0 而不是 -1：缓存键里 0 表示「拿不到时间」，与任何真实时间都不同，
    天然让该文件走「每次重算」的路径，不会误命中。
    """
    try:
        return int(path.stat().st_mtime_ns)
    except OSError:
        return 0


def keep_index(item: DedupItem, rule: str = "quality") -> tuple:
    """7 项字典序比较键，全部「大者胜」。

    顺序：无损 → 规格 → 码率 → 时长（0.30 s 网格量化，差 ≤0.30 s 视为平手）
    → 标签完整度 → 路径更浅更短 → 修改时间更早。

    为什么时长要量化：编码器在头部/尾部补零会让同一录音的两份时长差几十毫秒，
    不量化的话第 4 项几乎永远能分出胜负，第 5~7 项永远用不上。
    """
    info = item.track.info
    spec = DSD_FOLD.get(info.dsd_rate or "", (info.bit_depth or 0, info.sample_rate or 0))
    tags = item.track.working
    ratio = tags.filled_ratio()
    if tags.cover is not None or item.track.original.cover is not None:
        ratio += 0.04
    if (tags.lyrics or "").strip() or (item.track.original.lyrics or "").strip():
        ratio += 0.04
    path = item.path
    key = (
        int(bool(info.lossless)),                                       # 1 无损优先
        spec,                                                           # 2 规格更高
        int(info.bitrate or 0),                                         # 3 码率更高
        int(round(float(info.duration or 0.0) / 0.30)),                 # 4 时长更完整
        round(ratio, 3),                                                # 5 标签更完整
        (-len(path.parts), -len(str(path))),                            # 6 路径更浅更短
        -_stat_mtime_ns(path),                                          # 7 修改时间更早
    )
    if rule == "path":
        return (key[5],) + key[:5] + key[6:]
    if rule == "space":
        # 空间优先：有损（体积小）优先，再看谁更小
        return (key[0] * -1, -item.size) + key[1:]
    return key


def pick_keeper(items: Iterable[DedupItem], rule: str = "quality") -> Optional[DedupItem]:
    """按保留策略选出建议保留项（空集返回 ``None``）。"""
    candidates = list(items)
    if not candidates:
        return None
    return max(candidates, key=lambda item: keep_index(item, rule))


def validate_selection(groups: Iterable[DedupGroup]) -> list[str]:
    """执行前的代码层校验。返回错误文案列表，空列表＝可执行。

    这是 PRD「每组至少保留 1 个」的硬约束落地处：UI 只是把按钮点灰，真正的
    拒绝必须在这里，否则任何脚本化调用都能绕过。
    """
    errors: list[str] = []
    for group in groups:
        total = len(group.items)
        picked = len(group.selected_items)
        if picked > total - 1:
            errors.append(f"第 {group.gid} 组必须至少保留一个文件")
        keeper = group.keep_item
        if keeper is None:
            errors.append(f"第 {group.gid} 组没有指定保留项")
        elif keeper.selected:
            errors.append(f"第 {group.gid} 组的保留项不能被处理")
        keys = [item.key for item in group.items]
        if len(set(keys)) != len(keys):
            errors.append(f"第 {group.gid} 组存在同一文件的重复条目")
    return errors


def selected_paths(groups: Iterable[DedupGroup]) -> list[Path]:
    """待清理的文件路径，按 ``str(path).lower()`` 去重。

    CUE 多分轨共享同一个容器文件，逐条清理会把同一路径移多次 —— 第二次必然
    失败并污染失败清单，所以这里先去重。
    """
    seen: set[str] = set()
    result: list[Path] = []
    for group in groups:
        for item in group.selected_items:
            marker = str(item.path).lower()
            if marker in seen:
                continue
            seen.add(marker)
            result.append(item.path)
    return result


# ---------------------------------------------------------------- 比较节点与 D1


def _node_key(track: Track) -> str:
    """把曲目路径规整成比较节点的键：``resolve().lower()``。

    ``resolve()`` 让符号链接/相对路径/大小写差异落到同一个键上 —— 这是 CUE
    分轨能天然合并成同一节点的原因，也是「同一文件被两次拖入」不会被当成
    两份重复的原因。``resolve`` 失败时退化成原字符串，不抛。
    """
    try:
        return str(track.path.resolve()).lower()
    except OSError:
        return str(track.path).lower()


def build_items(tracks: Iterable[Track]) -> list[DedupItem]:
    """按 ``path.resolve().lower()`` 聚合为比较节点（CUE 分轨天然合并）。

    代表曲目优先取**整轨条目**（``cue_track is None``），其次取 ``cue_track``
    最小者：整轨条目带的是文件级 info（真实时长/位深/码率），保留策略要靠它
    比较规格；分轨条目的 info 是整轨的，时长按 CUE 索引另算，做文件级去重时
    反而会误导。
    不存在的文件不构节点（无法 stat、无法解码，永远不该进组）。
    """
    buckets: dict[str, list[Track]] = defaultdict(list)
    for track in tracks:
        if track is None or not track.exists:
            continue
        buckets[_node_key(track)].append(track)

    items: list[DedupItem] = []
    for key, members in buckets.items():
        ordered = sorted(
            members,
            key=lambda t: (t.cue_track if t.cue_track is not None else -1),
        )
        items.append(DedupItem(key=key, track=ordered[0], members=ordered))
    items.sort(key=lambda item: item.key)
    return items


def group_d0(
    items: Iterable[DedupItem], recording_ids: dict[str, str]
) -> list[list[DedupItem]]:
    """按 AcoustID 的 recording id 归组（D0，最强档）。

    ``recording_ids`` 是 ``{item.key: recording_id}``，由调用方用
    ``net.acoustid`` 查好后注入 —— 本模块不认识网络，也拿不到 fpcalc。
    这是刻意的依赖注入：``dedup`` 的自律是「外部依赖只有 ffmpeg + numpy」，
    一旦 import 了 ``net.acoustid``，纯离线的去重单测就全得联网打桩，
    而且 AcoustID 服务抖动会连带影响 D1/D2 的可用性。

    为什么 recording id 相同就算同一录音：那是 MusicBrainz 的音轨级标识，
    描述的是「这次录音」而不是「这个文件」。同一母带的 FLAC 与 MP3 字节不同、
    码率不同、时长甚至差几毫秒，但 recording id 一致 —— 这正是 D1 字节哈希
    覆盖不到、而用户最想找出来的那类重复（同一个文件存了两种码率）。

    只取长度 >= 2 的桶：单条文件自己一组不是重复。证据文案里带上 recording id，
    用户质疑「凭什么说这两首一样」时能看到可核查的凭据。
    """
    by_recording: dict[str, list[DedupItem]] = {}
    for item in items:
        recording_id = recording_ids.get(item.key)
        if not recording_id:
            # 没查过（未启用 D0）与查不到（AcoustID 库里没有）走同一条路：
            # 都不参与分组。它们的区别对用户没有意义，只会增加解释成本。
            continue
        by_recording.setdefault(recording_id, []).append(item)

    groups: list[list[DedupItem]] = []
    for recording_id, members in by_recording.items():
        if len(members) < 2:
            continue
        evidence = f"AcoustID 指纹一致（recording {recording_id}）"
        for item in members:
            item.tier = TIER_D0
            item.confidence = D0_CONF
            item.evidence = evidence
        groups.append(members)
    return groups


def group_d1(items: Iterable[DedupItem]) -> list[list[DedupItem]]:
    """D1：按大小分桶，只对同尺寸的候选做首/中/尾抽样哈希。

    先按大小分桶是必要的：1000 首曲库逐文件读 3 MB 哈希要几十秒，而按大小
    分桶后通常只剩个位数的候选（``_quick_digest`` 本身是纯 IO，无法并行加速）。
    """
    by_size: dict[int, list[DedupItem]] = defaultdict(list)
    for item in items:
        size = item.size
        if size > 0:
            by_size[size].append(item)

    groups: list[list[DedupItem]] = []
    for size, bucket in by_size.items():
        if len(bucket) < 2:
            continue
        by_digest: dict[str, list[DedupItem]] = defaultdict(list)
        for item in bucket:
            digest = _quick_digest(item.path, size)
            if not digest:
                continue  # 读失败（权限/占用）不参与，避免空 digest 互相命中
            by_digest[digest].append(item)
        for same in by_digest.values():
            if len(same) < 2:
                continue
            evidence = f"文件大小 {size / 1024 / 1024:.1f} MB，首/中/尾哈希一致"
            for item in same:
                item.tier = TIER_D1
                item.confidence = D1_CONF
                item.evidence = evidence
            groups.append(same)
    return groups


# ---------------------------------------------------------------- D2 聚类


def _pair_score(scores: dict[tuple[str, str], float], left: str, right: str) -> float:
    """取两节点之间的相似度，正反两种键序都查。

    相似度矩阵只存了一半（无序对），查的时候不试反向就会把一半的对比结果
    读成 0，表现为「明明很像的两首没被分到一组」。
    """
    return scores.get((left, right), scores.get((right, left), 0.0))


def _duration_gate(a: DedupItem, b: DedupItem) -> bool:
    """D2 时长门：``|Δ| <= max(2 s, 1% × 较长时长)``。"""
    first, second = a.duration, b.duration
    if first <= 0 or second <= 0:
        return True  # 时长未知时不做否决，交给指纹本身判
    return abs(first - second) <= max(2.0, 0.01 * max(first, second))


def cluster_d2(
    items: Iterable[DedupItem], options: Optional[DedupOptions] = None
) -> list[list[DedupItem]]:
    """D2：内容指纹聚类，用**贪心完全连通子图**而非并查集单链传递。

    并查集会把 ``A~B=0.95, B~C=0.95, A~C=0.80`` 连成三人组，而 A 与 C 其实
    并不像 —— 这正是"传递误判"导致整组被误删的经典路径。这里要求新成员与团内
    **每一个**已有成员都 ``S >= 阈值``，代价是边缘成员单独成小团（组数变多），
    符合"宁多组不误删"。
    """
    opts = options or DedupOptions()
    threshold = float(opts.threshold)

    usable = [
        item
        for item in items
        if item.fingerprint is not None and not item.fingerprint.is_empty()
    ]
    if len(usable) < 2:
        return []

    scores: dict[tuple[str, str], float] = {}
    for index, first in enumerate(usable):
        for second in usable[index + 1:]:
            if not opts.cross_format and first.fmt != second.fmt:
                continue
            if not _duration_gate(first, second):
                continue
            score = similarity(first.fingerprint, second.fingerprint)
            # 落在 [0.80, 阈值) 不降级 D3，直接丢弃：本期宁漏不误
            if score < threshold:
                continue
            scores[(first.key, second.key)] = score

    if not scores:
        return []

    by_key = {item.key: item for item in usable}
    order = sorted(scores.items(), key=lambda pair: pair[1], reverse=True)
    cliques: list[list[DedupItem]] = []
    for (left_key, right_key), _score in order:
        left, right = by_key[left_key], by_key[right_key]
        left_clique = next((c for c in cliques if any(m.key == left_key for m in c)), None)
        right_clique = next((c for c in cliques if any(m.key == right_key for m in c)), None)
        if left_clique is not None and left_clique is right_clique:
            continue  # 两个都已在同一团内
        if left_clique is not None and right_clique is not None:
            continue  # 分属两团：不做跨团合并（那正是传递误判）
        if left_clique is not None:
            if all(_pair_score(scores, right_key, m.key) >= threshold for m in left_clique):
                left_clique.append(right)
            continue
        if right_clique is not None:
            if all(_pair_score(scores, left_key, m.key) >= threshold for m in right_clique):
                right_clique.append(left)
            continue
        cliques.append([left, right])

    result: list[list[DedupItem]] = []
    for clique in cliques:
        if len(clique) < 2:
            continue
        segments = min(
            (len(item.fingerprint.segments) if item.fingerprint else 0) for item in clique
        )
        for item in clique:
            # 每项以它到团内其他成员的**最低**相似度计置信度：保守取值，
            # 避免一个高分对把整团的可信度抬到不该有的水平
            keys = [other.key for other in clique if other.key != item.key]
            floor_score = min(_pair_score(scores, item.key, key) for key in keys) if keys else 0.0
            if item.tier == TIER_D1:
                continue  # 已在 D1 组内的节点不改档（R2/R3：档位去重由 combine 负责）
            span = max(1e-6, 1.0 - threshold)
            item.tier = TIER_D2
            item.confidence = min(
                D2_MAX_CONF, 0.85 + 0.13 * (floor_score - threshold) / span
            )
            item.evidence = f"指纹相似度 {floor_score:.2f}（{max(1, segments)} 段中位）"
        result.append(clique)
    return result


# ---------------------------------------------------------------- D3 / D4


def group_d3(
    items: Iterable[DedupItem],
    options: Optional[DedupOptions] = None,
    *,
    gate: float = D3_DURATION_GATE,
) -> list[list[DedupItem]]:
    """D3：归一化「标题 + 歌手」相同且时长差 ≤ 3 s。

    标题与歌手**任一为空则不成组**：空标题在曲库里成百上千（未整理的抓轨文件），
    拿它当键会把整个曲库并成一组。时长排序后按门限切段，保证组内 max−min ≤ 门限。

    注意 D3 与 ``include_suspect`` 无关：D3 是"疑似同曲"，PRD 定稿要求它**始终
    可见但不勾选**（R4）；只有 D4「疑似副本」才默认隐藏。
    """
    buckets: dict[tuple[str, str], list[DedupItem]] = defaultdict(list)
    for item in items:
        tags = item.track
        title = _normal(tags.working.title or tags.original.title or "")
        artist = _normal(tags.working.artist or tags.original.artist or "")
        if not title or not artist:
            continue
        buckets[(title, artist)].append(item)

    groups: list[list[DedupItem]] = []
    for members in buckets.values():
        if len(members) < 2:
            continue
        ordered = sorted(members, key=lambda item: item.duration)
        current: list[DedupItem] = []
        for item in ordered:
            if current and item.duration - current[0].duration > gate:
                if len(current) >= 2:
                    groups.append(current)
                current = []
            current.append(item)
        if len(current) >= 2:
            groups.append(current)

    for group in groups:
        delta = max(item.duration for item in group) - min(item.duration for item in group)
        confidence = min(D3_MAX_CONF, 0.60 + 0.25 * (1.0 - delta / max(gate, 1e-6)))
        evidence = "标题/歌手一致，" + (f"时长差 {delta:.1f} s" if delta > 0 else "时长一致")
        for item in group:
            if item.tier in (TIER_D1, TIER_D2):
                continue
            item.tier = TIER_D3
            item.confidence = confidence
            item.evidence = evidence
    return groups


def group_d4(
    items: Iterable[DedupItem],
    options: Optional[DedupOptions] = None,
) -> list[list[DedupItem]]:
    """D4：剥掉副本标记后**基干相等**即命中。

    ``SequenceMatcher`` 只作置信度加分，不作判据（理由见 ``base_stem``）。
    ``include_suspect=False`` 时整档不产出（R4：默认隐藏）。
    """
    opts = options or DedupOptions()
    if not opts.include_suspect:
        return []

    buckets: dict[str, list[DedupItem]] = defaultdict(list)
    for item in items:
        stem = base_stem(item.path.stem)
        normalized = _normal(stem)
        if not normalized:
            continue
        buckets[normalized].append(item)

    groups: list[list[DedupItem]] = []
    for bucket in buckets.values():
        if len(bucket) < 2:
            continue
        base = base_stem(bucket[0].path.stem)
        for index, first in enumerate(bucket):
            for second in bucket[index + 1:]:
                ratio = SequenceMatcher(None, _normal(base_stem(first.path.stem)),
                                        _normal(base_stem(second.path.stem))).ratio()
                bonus = 0.10 * ratio
                if first.size and first.size == second.size:
                    bonus += 0.05
                if abs(first.duration - second.duration) <= D4_DURATION_GATE:
                    bonus += 0.05
                confidence = min(D4_MAX_CONF, 0.40 + bonus)
                evidence = f"文件名基干一致「{base}」，相似度 {ratio:.2f}"
                for item in (first, second):
                    if item.tier in (TIER_D1, TIER_D2, TIER_D3):
                        continue
                    item.tier = TIER_D4
                    item.confidence = max(item.confidence, confidence)
                    if not item.evidence:
                        item.evidence = evidence
        groups.append(bucket)
    return groups


# ---------------------------------------------------------------- R1–R6 组合


def _group_detail(mixed: dict[str, int], items: list[DedupItem]) -> str:
    """拼组的说明文案：``D1×2、D2×1`` 再加「不同格式，同一录音」。

    前缀是机器档位键（D1~D4），不做 i18n —— 这是给排障与报告用的技术标注，
    UI 层另有面向用户的措辞。
    """
    parts = [f"{tier}×{count}" for tier, count in sorted(mixed.items())]
    detail = "、".join(parts)
    if len({item.fmt for item in items}) > 1:
        detail += " · 不同格式，同一录音"
    return detail


def combine(
    items: Iterable[DedupItem],
    d1_groups: Iterable[list[DedupItem]],
    d2_groups: Iterable[list[DedupItem]],
    d3_groups: Iterable[list[DedupItem]],
    d4_groups: Iterable[list[DedupItem]],
    options: Optional[DedupOptions] = None,
    *,
    d0_groups: Optional[Iterable[list[DedupItem]]] = None,
) -> list[DedupGroup]:
    """按 R1–R6 把五档结果合成最终组，并落定 keep/selected。

    ``d0_groups`` 是 keyword-only 且默认空：既有调用方一行都不用改，
    行为与引入 D0 之前完全一致 —— 这条向后兼容是硬要求，因为查重是
    v1.8.2 已验收的功能，不能因为新增档位改变旧路径的结论。

    R0 D0 优先：D0 组最先占位，其后各档的重叠成员一律剔除。同一录音既有
    字节相同副本、又有不同码率另一版时，合成一组比拆成互相矛盾的两组更贴近
    用户认知（他要找的是「同一首」）。

    R2 档位去重：D3/D4 严格剔除已进 D0/D1/D2 的节点。
    R3 组内混合：D2 成员并入与之重叠的 D1 组，``tier`` 取最强档、``mixed`` 记
    各档人数。**不做**跨 D1 组的合并 —— 两个字节完全相同的组之间由一条 D2 边
    连起来时，合并等于凭空断言"这两组互为重复"，与宁漏不误的立场冲突。
    R4 默认勾选：D0/D1/D2 非保留项勾选；D3/D4 只展示、不勾选。
    R6 组内 key 两两不同：由 ``build_items`` 的节点聚合在构造期保证，末尾断言。
    """
    opts = options or DedupOptions()
    groups: list[list[DedupItem]] = []
    assigned: set[str] = set()

    # D0 最先处理：它是音轨级证据，比字节哈希更强。先占位之后，D1/D2 的
    # 重叠成员会因为「已分配」被剔除 —— 这正是我们要的：同一个录音既有字节
    # 相同的副本、又有不同码率的另一版时，它们应该合成一组（D0），而不是
    # 拆成「D1 一组 + D0 另一组」让用户面对两份互相矛盾的结论。
    for members in (d0_groups or ()):
        members = list(members)
        if len(members) < 2:
            continue
        groups.append(members)
        assigned.update(item.key for item in members)

    # D1 与 D0 可能重叠（同一录音既有字节相同的副本、又有不同码率的另一版）。
    # 这里沿用下面 D2 的「新人并入重叠组」模式：把没被 D0 占用的成员并进与它们
    # 重叠的那个组，而不是另起一组 —— 否则同一首会以 D0/D1 两个组出现，
    # 用户面对两份互相矛盾的结论。
    # 无 D0 时 assigned 为空、groups 为空，等价于旧行为（整组直接追加），
    # 所以这条改动对既有调用方完全透明。
    for members in d1_groups:
        members = list(members)
        if len(members) < 2:
            continue
        newcomers = [item for item in members if item.key not in assigned]
        if not newcomers:
            continue
        overlap_keys = {item.key for item in members}
        target = None
        best = 0
        for candidate in groups:
            count = sum(1 for item in candidate if item.key in overlap_keys)
            if count > best:
                target, best = candidate, count
        if target is not None:
            target.extend(newcomers)
            assigned.update(item.key for item in newcomers)
        elif len(newcomers) >= 2:
            groups.append(newcomers)
            assigned.update(item.key for item in newcomers)

    for clique in d2_groups:
        clique = list(clique)
        newcomers = [item for item in clique if item.key not in assigned]
        if not newcomers:
            continue
        overlap_keys = {item.key for item in clique}
        target = None
        best = 0
        for candidate in groups:
            count = sum(1 for item in candidate if item.key in overlap_keys)
            if count > best:
                target, best = candidate, count
        if target is not None:
            target.extend(newcomers)
            assigned.update(item.key for item in newcomers)
        elif len(newcomers) >= 2:
            groups.append(newcomers)
            assigned.update(item.key for item in newcomers)

    for bucket in d3_groups:
        members = [item for item in bucket if item.key not in assigned]
        if len(members) < 2:
            continue
        groups.append(members)
        assigned.update(item.key for item in members)

    if opts.include_suspect:
        for bucket in d4_groups:
            members = [item for item in bucket if item.key not in assigned]
            if len(members) < 2:
                continue
            groups.append(members)
            assigned.update(item.key for item in members)

    built: list[DedupGroup] = []
    for members in groups:
        tiers = [item.tier for item in members]
        # 组标签取最强档。用位置索引而不是 TIER_ORDER.index：中间态的空档位
        # （理论上不该出现，但 combine 是公开函数）会让 .index 抛 ValueError。
        known = [tier for tier in tiers if tier in TIER_ORDER]
        strongest = min(known, key=TIER_ORDER.index) if known else TIER_D4
        mixed = dict(Counter(known or tiers))
        keeper = pick_keeper(members, opts.keep_rule)
        for item in members:
            item.keep = item is keeper
            item.selected = (not item.keep) and item.tier in (TIER_D0, TIER_D1, TIER_D2)
        wasted = sum(item.size for item in members) - (keeper.size if keeper else 0)
        built.append(
            DedupGroup(
                tier=strongest,
                items=members,
                detail=_group_detail(mixed, members),
                wasted_bytes=max(0, wasted),
                mixed=mixed,
            )
        )

    built.sort(key=lambda group: (TIER_ORDER.index(group.tier), -group.wasted_bytes))
    for index, group in enumerate(built, start=1):
        group.gid = index
        keys = [item.key for item in group.items]
        if len(set(keys)) != len(keys):
            log.error("去重组 %d 出现同一文件多条（已丢弃该组）：%s", index, keys)
    return [group for group in built if len(group.items) >= 2]


# ---------------------------------------------------------------- 导出


def export_groups_csv(groups: Iterable[DedupGroup], target: Path | str) -> Path:
    """导出分组清单（UTF-8-SIG，Excel 直接打开不乱码）。"""
    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "组号",
                "判定档",
                "置信度",
                "判定依据",
                "文件名",
                "路径",
                "格式",
                "规格",
                "大小",
                "动作",
                "保留项路径",
            ]
        )
        for group in groups:
            keeper = group.keep_item
            keeper_path = str(keeper.path) if keeper else ""
            for item in group.items:
                info = item.track.info
                writer.writerow(
                    [
                        group.gid,
                        item.tier,
                        f"{item.confidence:.2f}",
                        item.evidence,
                        item.path.name,
                        str(item.path),
                        item.fmt.lstrip(".").upper(),
                        info.spec_text,
                        human_size(item.size),
                        "保留" if item.keep else "待清理",
                        keeper_path,
                    ]
                )
    return path


# ---------------------------------------------------------------- 主流程


def _is_cancelled(cancel: Optional[Callable[[], bool]]) -> bool:
    """问取消回调「是否该停」；回调缺失或抛异常都按「不取消」处理。

    回调抛异常若向上传播，一次偶发的 UI 异常就会让整批扫描崩在中间；
    按「继续」处理至少能把结果跑出来。
    """
    if cancel is None:
        return False
    try:
        return bool(cancel())
    except Exception:  # noqa: BLE001 - 取消回调不该因内部异常而中断扫描
        return False


def _emit(
    progress: Optional[Callable[[str, int, int], None]], phase: str, done: int, total: int
) -> None:
    """发一次进度回调；回调缺失或抛异常都静默忽略。

    进度是纯展示信息，它出问题绝不能中断扫描本身 —— 这与
    ``_is_cancelled`` 是同一套容错原则。
    """
    if progress is None:
        return
    try:
        progress(phase, int(done), int(total))
    except Exception:  # noqa: BLE001 - 进度回调异常不得阻断扫描
        log.debug("进度回调异常（忽略）", exc_info=True)


def find_dedup_groups(
    tracks: Iterable[Track],
    settings: Any = None,
    cancel: Optional[Callable[[], bool]] = None,
    progress: Optional[Callable[[str, int, int], None]] = None,
    *,
    options: Optional[DedupOptions] = None,
    d0_recording_ids: Optional[dict[str, str]] = None,
) -> DedupResult:
    """一键去重主流程：构建节点 → D1 → D2 → D3/D4 → R1–R6 组合。

    ``progress(phase, done, total)`` 的 ``phase`` 是机器键（见 ``PHASE_*``），
    中文文案由 UI 层翻译 —— core 不认识 i18n。

    取消后**不丢弃**已完成的分组（``cancelled=True`` 但 ``groups`` 照常返回）：
    用户扫了 3 分钟点停止，如果连已经算出来的 18 组都清掉，等于惩罚他等待。
    """
    started = time.monotonic()
    opts = options if options is not None else (
        DedupOptions.from_settings(settings) if settings is not None else DedupOptions()
    )
    result = DedupResult(ffmpeg_missing=opts.ffmpeg is None)
    track_list = [track for track in tracks if track is not None]

    # ---- 阶段 1/4：比较节点 ----
    _emit(progress, PHASE_BUILD, 0, 1)
    items = build_items(track_list)
    keys = {item.key for item in items}
    missing = {_node_key(track) for track in track_list if _node_key(track) not in keys}
    result.scanned = len(items)
    result.unreadable = len(missing)
    # D0 分组放在这里而不是「D1 之后」：它是纯字典分桶，没有任何 IO，
    # 早点算完可以让后面每一条取消分支都能带上它 —— 取消时丢掉已算出的 D0 组
    # 等于惩罚用户等待（用户点了停止，看到的组却凭空少了一批）。
    d0_groups: list[list[DedupItem]] = (
        group_d0(items, d0_recording_ids) if d0_recording_ids else []
    )
    _emit(progress, PHASE_BUILD, 1, 1)
    if _is_cancelled(cancel):
        result.cancelled = True
        result.groups = combine(items, [], [], [], [], opts, d0_groups=d0_groups)
        result.elapsed = time.monotonic() - started
        return result

    # ---- 阶段 2/4：D1 字节抽样哈希 ----
    _emit(progress, PHASE_HASH, 0, max(1, len(items)))
    d1_groups = group_d1(items)
    _emit(progress, PHASE_HASH, len(items), max(1, len(items)))
    if _is_cancelled(cancel):
        result.cancelled = True
        result.groups = combine(items, d1_groups, [], [], [], opts, d0_groups=d0_groups)
        result.elapsed = time.monotonic() - started
        return result

    # ---- 阶段 3/4：D2 内容指纹 ----
    d2_groups: list[list[DedupItem]] = []
    if opts.ffmpeg and items:
        _emit(progress, PHASE_FINGERPRINT, 0, len(items))
        # D1 组内成员字节完全相同 → 只需解一次。3 份 100 MB FLAC 各解 3 段
        # 是 9 次解码，省下 6 次是这一档最容易拿到的性能。
        # 映射 "副本 key -> 代表 item"，代表项才真正进线程池。
        aliases: dict[str, DedupItem] = {}
        for members in d1_groups:
            owner = members[0]
            for item in members[1:]:
                aliases[item.key] = owner
        by_key = {item.key: item for item in items}
        targets = [item for item in items if item.key not in aliases]

        computed: dict[str, Optional[Fingerprint]] = {}
        done = 0
        cache = _default_cache()
        with ThreadPoolExecutor(max_workers=max(1, opts.workers)) as pool:
            futures = {
                pool.submit(fingerprint, item.path, item.track.info, opts, cache): item
                for item in targets
            }
            for future in as_completed(futures):
                item = futures[future]
                try:
                    fp = future.result()
                except Exception as exc:  # noqa: BLE001 - 单文件异常不得中断整批
                    log.warning("指纹计算失败 %s：%s", item.path, exc)
                    fp = None
                computed[item.key] = fp
                item.fingerprint = fp
                done += 1
                # 副本跟着代表项的进度走，否则总进度永远到不了 100%
                done += len([k for k, owner in aliases.items() if owner.key == item.key])
                if fp is None or fp.is_empty():
                    result.unreadable += 1
                _emit(progress, PHASE_FINGERPRINT, min(done, len(items)), len(items))
                if _is_cancelled(cancel):
                    for pending in futures:
                        pending.cancel()
                    break
        for key, owner in aliases.items():
            item = by_key.get(key)
            if item is not None:
                item.fingerprint = computed.get(owner.key)
                if item.fingerprint is None or item.fingerprint.is_empty():
                    result.unreadable += 1
        _emit(progress, PHASE_FINGERPRINT, done, len(items))
        d2_groups = cluster_d2(items, opts)
    elif not opts.ffmpeg:
        log.warning("未找到 ffmpeg，内容指纹不可用，本次仅按字节/标签/文件名判定")

    if _is_cancelled(cancel):
        result.cancelled = True
        result.groups = combine(
            items, d1_groups, d2_groups, [], [], opts, d0_groups=d0_groups)
        result.elapsed = time.monotonic() - started
        return result

    # ---- 阶段 4/4：D3 / D4 + 组合 ----
    _emit(progress, PHASE_META, 0, 2)
    d3_groups = group_d3(items, opts)
    _emit(progress, PHASE_META, 1, 2)
    d4_groups = group_d4(items, opts)
    groups = combine(
        items, d1_groups, d2_groups, d3_groups, d4_groups, opts, d0_groups=d0_groups)
    _emit(progress, PHASE_META, 2, 2)

    result.groups = groups
    result.elapsed = time.monotonic() - started
    log.info(
        "去重扫描完成：%d 个比较节点，%d 组，可释放 %s，耗时 %.1f s",
        result.scanned,
        len(groups),
        human_size(result.total_wasted),
        result.elapsed,
    )
    return result


class DedupEngine:
    """按类图约定的门面：所有方法都是模块函数的别名（无第二份实现）。

    保留这个类是为了让调用方可以 ``DedupEngine.similarity(...)`` 这样按"引擎"
    组织调用，同时 core 内部与测试仍然直接使用模块函数（更易 monkeypatch）。
    """

    find_dedup_groups = staticmethod(find_dedup_groups)
    decode_mono = staticmethod(decode_mono)
    chroma = staticmethod(chroma)
    segment_starts = staticmethod(segment_starts)
    segment_similarity = staticmethod(segment_similarity)
    similarity = staticmethod(similarity)
    fingerprint = staticmethod(fingerprint)
    base_stem = staticmethod(base_stem)
    keep_index = staticmethod(keep_index)
    validate_selection = staticmethod(validate_selection)
    export_groups_csv = staticmethod(export_groups_csv)
