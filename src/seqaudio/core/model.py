"""核心数据模型：音频信息、标签、曲目条目、处理状态。

设计原则：
1. ``original`` 保留磁盘上的原始标签快照，任何写入都基于 ``working`` 生成，
   便于「撤销 / 不覆盖已有信息 / 差异预览」。
2. 所有字段可序列化，支持任务保存与断点续处理。
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional, Any


# ---------------------------------------------------------------- 格式清单

#: 无损格式（P0 重点适配）
LOSSLESS_EXTS: frozenset[str] = frozenset(
    {".flac", ".ape", ".wav", ".wave", ".wv", ".tta", ".m4a", ".dsf", ".dff", ".aif", ".aiff"}
)

#: 有损格式（兼容兜底）
LOSSY_EXTS: frozenset[str] = frozenset({".mp3", ".aac", ".ogg", ".oga", ".opus", ".mpc", ".wma"})

#: SACD 光盘镜像（需 sacd_extract 解析，内部是 DSD 音频）
SACD_EXTS: frozenset[str] = frozenset({".iso"})

#: 需要 ffmpeg 兜底探测的扩展名（mutagen 不支持这些容器/编码）
EXTRA_EXTS: frozenset[str] = frozenset(
    {
        ".shn", ".tak", ".ofr", ".osq", ".rka", ".la",   # 无损编码
        ".caf", ".au", ".w64", ".rf64", ".mp4",          # PCM/ALAC/ALS 容器
        ".aob", ".thd", ".mlp", ".rmvb",                 # DVD-Audio / TrueHD / RealMedia
        ".mka", ".302", ".raw",                          # Matroska / SMPTE 302M / 裸流
    }
)

SUPPORTED_EXTS: frozenset[str] = LOSSLESS_EXTS | LOSSY_EXTS | EXTRA_EXTS | SACD_EXTS

#: 加密格式：明确不支持、不解密，导入时直接跳过并提示
ENCRYPTED_EXTS: frozenset[str] = frozenset(
    {".ncm", ".qmc", ".qmc0", ".qmc2", ".qmc3", ".qmcflac", ".qmcogg", ".kgm", ".kgma", ".tm0", ".tm2", ".tm3", ".xm"}
)

CUE_EXT = ".cue"


class TrackStatus(str, enum.Enum):
    """单条曲目的处理状态。"""

    PENDING = "待处理"
    READING = "读取中"
    MATCHED = "已匹配"
    NEEDS_REVIEW = "待人工确认"
    WRITING = "写入中"
    DONE = "完成"
    SKIPPED = "已跳过"
    FAILED = "失败"
    UNSUPPORTED = "不支持"

    @property
    def is_terminal(self) -> bool:
        """状态是否已到终态（不会再变）。

        「进行中」的三种（读取/匹配/写入）不算终态 —— 批量处理的进度计数、
        「是否全部完成」的判断都靠这个区分，判错会导致进度条永远停在 99%。
        """
        return self in (TrackStatus.DONE, TrackStatus.SKIPPED, TrackStatus.FAILED, TrackStatus.UNSUPPORTED)


class ConflictMode(str, enum.Enum):
    """已有标签冲突策略（需求 3.2.6）。"""

    KEEP_EXISTING = "不覆盖已有信息"
    OVERWRITE = "强制覆盖"
    FILL_EMPTY_ONLY = "仅空白才填充"


class LyricsMode(str, enum.Enum):
    """歌词输出模式（需求 3.3）。"""

    EMBED = "内嵌到标签"
    SIDECAR = "生成 .lrc 文件"
    BOTH = "两者都要"
    OFF = "不处理歌词"


# ---------------------------------------------------------------- 音频技术信息


@dataclass
class AudioInfo:
    """音频流技术参数，用于列表展示与筛选（需求 3.1.3）。"""

    fmt: str = ""                     # FLAC / APE / WAV / DSF / MP3 ...
    lossless: bool = False
    bitrate: Optional[int] = None      # bps
    sample_rate: Optional[int] = None  # Hz
    bit_depth: Optional[int] = None    # bit
    channels: Optional[int] = None
    duration: Optional[float] = None   # 秒
    dsd_rate: Optional[str] = None     # DSD64 / DSD128 ...
    file_size: int = 0

    # ---- 展示辅助 ----
    @property
    def bitrate_text(self) -> str:
        """码率的展示文本，如 ``1411 kbps``；无值时给全角破折号占位。"""
        if not self.bitrate:
            return "—"
        return f"{self.bitrate / 1000:.0f} kbps"

    @property
    def sample_rate_text(self) -> str:
        """采样率展示文本，如 ``44.1 kHz``（用 ``:g`` 去掉多余的 .0）。"""
        if not self.sample_rate:
            return "—"
        return f"{self.sample_rate / 1000:g} kHz"

    @property
    def depth_text(self) -> str:
        """位深展示文本。DSD 优先显示 DSD64/128 这类速率名 —— DSD 没有「位深」
        概念，硬套 1 bit 会让用户误以为音质很低。
        """
        if self.dsd_rate:
            return self.dsd_rate
        if self.bit_depth:
            return f"{self.bit_depth} bit"
        return "—"

    @property
    def spec_text(self) -> str:
        """一行式规格描述，如 ``24bit/96kHz`` 或 ``DSD64/2.8MHz``。"""
        if self.dsd_rate:
            return self.dsd_rate
        parts = []
        if self.bit_depth:
            parts.append(f"{self.bit_depth}bit")
        if self.sample_rate:
            parts.append(f"{self.sample_rate / 1000:g}kHz")
        return "/".join(parts) or "—"

    @property
    def duration_text(self) -> str:
        """时长展示文本，如 ``4:05``；未知时给占位符。"""
        if not self.duration:
            return "—"
        total = int(self.duration)
        return f"{total // 60}:{total % 60:02d}"

    @property
    def kind_text(self) -> str:
        """格式种类的展示文本（含 DSD/PCM 的区分）。"""
        return "无损" if self.lossless else "有损"

    @property
    def tier(self) -> str:
        """音质档位（11 档之一，值与 ``QualityTier`` 的 value 相同）。

        只在软件内展示与筛选，**不影响**任何写盘行为。

        为什么在里面才 import
        ---------------------
        ``quality`` 需要读 ``AudioInfo`` 的字段，但用的是鸭子类型、不 import
        本模块的类。放在函数里 import 是为了让「model → quality」这条边只在
        真正被调用时才建立，避免与将来可能出现的反向引用成环，也省掉不关心
        音质的路径（写标签、重命名）的一次模块加载。
        """
        from .quality import classify

        return classify(self).value

    @property
    def tier_text(self) -> str:
        """音质档位的展示文本。

        目前与 ``tier`` 同值；留成独立入口是为了将来能加副标题（如把
        ``CD 级`` 展开成 ``CD 级 · 16bit/44.1kHz``）而不动调用方。
        """
        return self.tier


# ---------------------------------------------------------------- 标签集合


@dataclass
class Tags:
    """统一标签视图，屏蔽 VorbisComment / ID3 / APEv2 / MP4 原子差异。"""

    title: str = ""
    artist: str = ""
    album: str = ""
    albumartist: str = ""
    date: str = ""          # 发行时间，尽量保留 ``YYYY`` 或 ``YYYY-MM-DD``
    genre: str = ""
    track: str = ""         # 曲目号，可含 ``3/12`` 形式
    disc: str = ""          # 碟号
    comment: str = ""
    lyrics: str = ""
    cover: Optional[bytes] = None       # 封面原始字节（JPG/PNG）
    cover_mime: str = ""
    extra: dict[str, list[str]] = field(default_factory=dict)  # 未映射的原始键值

    #: 参与「补全」的文本字段（封面与歌词单独处理）
    TEXT_FIELDS: tuple[str, ...] = (
        "title", "artist", "album", "albumartist", "date", "genre", "track", "disc",
    )

    def get(self, key: str) -> str:
        """按字段名取文本值。

        不存在或为 ``None`` 时统一返回空串，调用方可以无脑 ``.strip()`` —— 
        标签补全逻辑里到处是「取出来判断是否为空」，这里不开特例能省掉大量判空。
        """
        return getattr(self, key, "") or ""

    def set(self, key: str, value: str) -> None:
        """按字段名写文本值；字段不存在时静默忽略（容忍外部传入的未知键）。"""
        if hasattr(self, key):
            setattr(self, key, value or "")

    def is_blank(self) -> bool:
        """是否所有参与补全的文本字段都为空。

        只看 ``TEXT_FIELDS``（封面与歌词不算）：一个只有封面的文件在语义上
        仍是「没有标签」，应当被匹配流程当作空白处理。
        """
        return not any(self.get(k).strip() for k in self.TEXT_FIELDS)

    def filled_ratio(self) -> float:
        """字段填充率，用于置信度评分。"""
        keys = self.TEXT_FIELDS
        return sum(1 for k in keys if self.get(k).strip()) / len(keys)

    def copy(self) -> "Tags":
        """深拷贝一份（封面字节共享引用，不复制，避免大图重复占内存）。"""
        return Tags(**{**{f: getattr(self, f) for f in self.__dataclass_fields__}})

    def merge(self, new: "Tags", mode: ConflictMode = ConflictMode.FILL_EMPTY_ONLY) -> list[str]:
        """按冲突策略把 ``new`` 合并进自身，返回实际发生变更的字段名列表。"""
        changed: list[str] = []
        for key in self.TEXT_FIELDS:
            incoming = (new.get(key) or "").strip()
            if not incoming:
                continue
            current = (self.get(key) or "").strip()
            if mode is ConflictMode.KEEP_EXISTING and current:
                continue
            if mode is ConflictMode.FILL_EMPTY_ONLY and current:
                continue
            if current != incoming:
                setattr(self, key, incoming)
                changed.append(key)
        if new.cover and mode is not ConflictMode.KEEP_EXISTING:
            if self.cover is None or mode is ConflictMode.OVERWRITE:
                if self.cover != new.cover:
                    self.cover, self.cover_mime = new.cover, new.cover_mime
                    changed.append("cover")
        if new.lyrics and mode is ConflictMode.OVERWRITE:
            if self.lyrics != new.lyrics:
                self.lyrics = new.lyrics
                changed.append("lyrics")
        return changed

    def to_dict(self) -> dict[str, Any]:
        """转成可 JSON 序列化的字典（封面字节转 base64，无封面时为 None）。"""
        d = {k: v for k, v in asdict(self).items() if k != "cover"}
        d["has_cover"] = bool(self.cover)
        return d


@dataclass
class MatchCandidate:
    """联网匹配得到的一条候选结果（需求 3.2.5 候选列表）。"""

    source: str
    title: str = ""
    artist: str = ""
    album: str = ""
    albumartist: str = ""
    date: str = ""
    genre: str = ""
    track: str = ""
    disc: str = ""
    release_id: str = ""
    recording_id: str = ""
    cover_url: str = ""
    cover: Optional[bytes] = None
    cover_mime: str = ""
    duration: float = 0.0        # 候选曲目时长（秒），0 表示未知，用于评分区分同名异版
    raw_score: float = 0.0      # 数据源自带的相关度 0~1
    confidence: float = 0.0     # 聚合后的最终置信度 0~1
    note: str = ""

    def to_tags(self) -> "Tags":
        """把候选转成待写入的 ``Tags``；缺 albumartist 时用 artist 兜底。"""
        return Tags(
            title=self.title,
            artist=self.artist,
            album=self.album,
            albumartist=self.albumartist or self.artist,
            date=self.date,
            genre=self.genre,
            track=self.track,
            disc=self.disc,
            cover=self.cover,
            cover_mime=self.cover_mime,
        )

    @property
    def label(self) -> str:
        """候选的展示标签，形如 ``歌手 - 歌名（专辑 / 年份）``。

        给「候选列表」用的人类可读摘要：同名不同版（live/remix/不同专辑）
        必须能一眼分开，所以专辑与年份括号附在后面。
        """
        flags = []
        if self.album:
            flags.append(self.album)
        if self.date:
            flags.append(self.date[:4])
        head = f"{self.artist} - {self.title}" if self.artist else self.title
        return head + (f"（{' / '.join(flags)}）" if flags else "")


# ---------------------------------------------------------------- CUE 结构


@dataclass
class CueTrack:
    """CUE 中的单条曲目。"""

    number: int
    title: str = ""
    performer: str = ""
    start_ms: int = 0
    end_ms: int = 0
    pregap_ms: int = 0          # INDEX 00：本轨预间隙起点（上一轨的结束边界）

    @property
    def duration(self) -> float:
        """本轨时长（秒）。

        用下一轨的起点减本轨起点算出来；末轨没有下一轨，由解析器在收尾时
        用音频总长补齐，所以这里只需 ``max(0, ...)`` 防止脏数据给出负值。
        """
        return max(0.0, (self.end_ms - self.start_ms) / 1000.0)


@dataclass
class CueSheet:
    """整轨 CUE 解析结果（需求 3.1.2）。"""

    cue_path: Path
    audio_file: Optional[Path] = None
    title: str = ""
    performer: str = ""
    album: str = ""
    genre: str = ""
    date: str = ""
    tracks: list[CueTrack] = field(default_factory=list)
    #: CUE 里 FILE 行的条数。1 = 整轨文件+索引（可展开分轨）；
    #: >1 = 「每轨一个文件」的索引清单（EAC 分轨抓轨模式），文件本身就是
    #: 单曲，再展开只会把一首歌复制成 N 行（v1.8.2 KuschelRock 19→361 实测）。
    file_count: int = 0
    encoding_used: str = ""
    warnings: list[str] = field(default_factory=list)
    #: 来自 SACD ISO 光盘镜像（而不是 .cue 文件）
    sacd: bool = False
    area: str = ""
    channels: int = 0

    @property
    def is_single_track(self) -> bool:
        """该 CUE 是否只有一个曲目（整轨镜像常见的退化情形）。"""
        return len(self.tracks) <= 1


# ---------------------------------------------------------------- 曲目条目


@dataclass(eq=False)
class Track:
    """列表中的一条曲目（一个音频文件）。

    ``eq=False``：刻意使用**身份比较**。dataclass 默认的字段级 ``==`` 会让
    两个内容相同但不同文件的 Track 互相相等，导致 ``list.index(track)``
    定位到错误的行 —— 深层比较上百个字段在大曲库下还会明显拖慢刷新。
    """

    path: Path
    info: AudioInfo = field(default_factory=AudioInfo)
    original: Tags = field(default_factory=Tags)   # 磁盘原始标签快照
    working: Tags = field(default_factory=Tags)    # 待写入的目标标签
    status: TrackStatus = TrackStatus.PENDING
    confidence: float = 0.0                        # 匹配置信度 0~1
    source: str = ""                               # 匹配来源
    notes: list[str] = field(default_factory=list)  # 处理说明 / 错误详情
    cue: Optional[CueSheet] = None
    cue_track: Optional[int] = None                 # 分轨索引（指向 cue.tracks，整轨展开后的第几轨）
    lyrics_src: str = ""                           # 歌词来源（本地/网络）
    lyrics_sidecar: str = ""                       # 待写入 .lrc 的歌词正文
    authenticity: Optional[Any] = None              # 真假无损鉴定结果（AuthenticityResult）
    changed_fields: list[str] = field(default_factory=list)
    backup_path: Optional[Path] = None
    elapsed_ms: int = 0
    auto_aligned: bool = False                      # working 是否由「占位符按文件名补全」自动对齐

    # ---- 派生属性 ----
    @property
    def name(self) -> str:
        """文件名（含扩展名）：列表里「文件名」列的显示源，也用于日志。

        取 ``path.name`` 而不是把路径存一遍：CUE 分轨与整轨共享同一个 path，
        各存一份副本只会让重命名后出现不同步。
        """
        return self.path.name

    @property
    def title(self) -> str:
        """显示用歌名：working → original → 文件名主干，三级回退。

        必须回退到文件名：很多抓轨文件一个标签都没有，列表里整片空白用户
        根本没法判断哪首是哪首。三级顺序也说明「用户的编辑（working）优先于
        文件里的原始值（original）」。
        """
        return self.working.title or self.original.title or self.path.stem

    @property
    def artist(self) -> str:
        """显示用歌手：working 优先于 original，都没有时为空串。

        不回退到文件名：文件名里的歌手常带分隔符与专辑前缀，猜错了比空着更误导。
        """
        return self.working.artist or self.original.artist

    @property
    def album(self) -> str:
        """显示用专辑：working 优先于 original。"""
        return self.working.album or self.original.album

    @property
    def cue_track_entry(self) -> Optional["CueTrack"]:
        """当前分轨对应的 CueTrack（整轨展开后才非空）。"""
        if self.cue is not None and self.cue_track is not None:
            if 0 <= self.cue_track < len(self.cue.tracks):
                return self.cue.tracks[self.cue_track]
        return None

    @property
    def duration_text(self) -> str:
        """时长展示：分轨显示该轨时长，整轨显示文件总时长。"""
        entry = self.cue_track_entry
        if entry is not None:
            total = int(entry.duration)
            return f"{total // 60}:{total % 60:02d}"
        return self.info.duration_text

    @property
    def exists(self) -> bool:
        """文件当前是否还在磁盘上（捕获 OSError）。

        包 try 是因为 Windows 上路径过长或盘符被卸载时 ``exists()`` 本身会抛
        ``OSError``，而所有调用方（清理、去重、导出）都把它当纯判断用，
        让它抛出去会把整批处理打断。
        """
        try:
            return self.path.exists()
        except OSError:
            return False

    def note(self, message: str) -> None:
        """追加一条处理备注（去重，保持首次出现的顺序）。

        去重是必要的：同一首歌可能被「去水印」「去序号」「自动对齐」各记一次，
        重复的相同文字会把详情面板刷满，用户看不到真正不同的那几条。
        """
        if message and message not in self.notes:
            self.notes.append(message)

    def reset_working(self) -> None:
        """把 working 回滚为原始标签。"""
        self.working = self.original.copy()
        self.changed_fields.clear()

    def to_dict(self) -> dict[str, Any]:
        """导出为可 JSON 化的字典（报表、诊断快照、测试断言共用）。

        ``confidence`` 保留三位小数：匹配分数是浮点，原值会写出
        ``0.8749999999999999`` 这种噪声，报表里读不出信息。

        只导出 ``working`` 标签而不带 ``original``：报表描述的是「处理后的结果」，
        两个都带会让 CSV 宽度翻倍且没人分得清该看哪一列。
        """
        return {
            "path": str(self.path),
            "status": self.status.value,
            "confidence": round(self.confidence, 3),
            "source": self.source,
            "notes": self.notes,
            "info": asdict(self.info),
            "tags": self.working.to_dict(),
        }
