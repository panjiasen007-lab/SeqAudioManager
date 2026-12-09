"""配置与预设方案（需求 3.2.7 / 3.6.13 / 4.5）。

配置文件位置遵循 ``paths.data_dir()``：绿色运行时落在程序目录 ``data/``，
不可写时回落到 ``%APPDATA%/SeqAudioManager``。
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, ClassVar, Optional

from . import paths
from .model import ConflictMode, LyricsMode
from .rename import DEFAULT_TEMPLATE
from .watermark import DEFAULT_SEGMENT_PATTERNS, DEFAULT_STRONG_PATTERNS


def _clamp_int(value: Any, low: int, high: int, fallback: int) -> int:
    """整数钳制：非法类型/数值回落到默认值，越界折到边界。"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return fallback
    return max(low, min(high, number))


def _clamp_float(value: Any, low: float, high: float, fallback: float) -> float:
    """浮点钳制：``nan``/``inf`` 也当作非法（它们会让 DSP 增益算出 nan）。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    if number != number or number in (float("inf"), float("-inf")):  # nan / inf
        return fallback
    return max(low, min(high, number))


#: 文本形式的「真」/「假」（配置文件会被手改、也会被别的工具重写）
_TRUE_TEXT = ("1", "true", "yes", "on")
_FALSE_TEXT = ("0", "false", "no", "off", "")


def _clamp_bool(value: Any, fallback: bool) -> bool:
    """布尔钳制：认得 ``"false"`` / ``"0"`` 这类文本，而不是一律当真值。

    为什么不用 ``bool(value)``：``bool("false") is True``。配置文件被手改或由
    别的工具重写时，用户明明写了「关」，程序却按「开」行为 —— 这种「关了没关」
    比崩溃更难排查。认不出的类型回落到默认值。
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in _TRUE_TEXT:
        return True
    if text in _FALSE_TEXT:
        return False
    return fallback


@dataclass
class Settings:
    # ---- 免责声明 ----
    accepted_disclaimer: str = ""          # 记录接受版本与时间
    disclaimer_version: str = "1.0"

    # ---- 标签覆盖策略 ----
    conflict_mode: str = ConflictMode.FILL_EMPTY_ONLY.value
    fill_album_from_cue: bool = True

    # ---- 网络与数据源 ----
    online_enabled: bool = True
    use_musicbrainz: bool = True
    use_coverart: bool = True
    use_lrclib: bool = True
    use_itunes: bool = True          # iTunes Search：元数据 + 封面（Apple 公开接口）
    use_netmusic: bool = True        # 网易云：元数据 + 歌词 + 封面（社区接口，兜底）
    use_qqmusic: bool = True         # QQ 音乐：元数据 + 歌词 + 封面（社区接口，兜底）
    use_local_lyrics: bool = True
    acoustid_key: str = ""                 # 音频指纹（P1，可留空）
    http_proxy: str = ""
    concurrency: int = 4
    request_timeout: float = 12.0
    min_request_interval: float = 1.1      # MusicBrainz 要求 1 req/s
    cache_ttl_days: int = 30
    match_threshold: float = 0.62          # 低于该置信度转人工确认

    # ---- 歌词 ----
    lyrics_mode: str = LyricsMode.SIDECAR.value
    clean_lyrics: bool = True
    prefer_synced: bool = True

    # ---- 写入与备份 ----
    backup_enabled: bool = True
    backup_mirror: bool = True
    backup_root: str = ""
    id3_version: int = 4
    compat_mode: bool = False              # 老播放器兼容：ID3v2.3 + UTF-16
    clear_cover_when_no_match: bool = False

    # ---- 水印 ----
    watermark_enabled: bool = True
    clean_title_watermark: bool = True
    clean_albumartist_watermark: bool = True
    clear_comment: bool = True             # 默认清空注释字段全部内容（抓轨/下载工具塞的垃圾）
    strong_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_STRONG_PATTERNS))
    segment_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_SEGMENT_PATTERNS))
    custom_words: list[str] = field(default_factory=list)
    replace_watermarked_cover: bool = True
    strip_track_numbers: bool = True       # 清洗时去除标题开头的曲目序号

    # ---- 重命名 ----
    rename_enabled: bool = False
    rename_template: str = DEFAULT_TEMPLATE

    # ---- 扫描与过滤 ----
    recursive_scan: bool = True
    min_duration_sec: float = 30.0         # 过滤短视频 BGM / 广告音频
    cue_split_trim_pregap: bool = False    # CUE 分轨在下一轨 INDEX 00 处截止（去掉轨尾预间隙）
    #: 分轨输出格式：``flac`` 无损压缩 / ``wav`` 无压缩 PCM（体积与原盘接近）。
    #: WAV 的位深跟随源文件（16bit 出 s16、24bit 出 s24），不做降位深。
    cue_split_format: str = "flac"
    skip_encrypted: bool = True

    # ---- 一键去重（v1.9）----
    # 六项全部走 from_dict 的白名单 + 钳制，旧 config.json 没有这些键时走
    # dataclass 默认值，无需迁移脚本。默认值即产品定稿：3 段 × 20 s、阈值 0.92
    # （实测同源 1.0000 / 异曲 0.0008，中点极宽，留足余量）、默认跨格式比较
    # —— FLAC 与其转出的 MP3 共存是最典型的重复场景（PRD US-5 / Q3）。
    dedup_fingerprint_seconds: int = 20       # 每段解码秒数 [5, 60]
    dedup_fingerprint_segments: int = 3       # 采样段数 [1, 5]，1 时相似度=单段值
    dedup_similarity_threshold: float = 0.92  # D2 判同阈值 [0.80, 0.995]
    dedup_cross_format: bool = True           # False 时 D2 只比较同后缀
    dedup_include_suspect: bool = False       # True 才展示 D4「疑似副本」组
    # 查重 D0 档（AcoustID 指纹判定同一录音）。默认关：慢（每首 1~3 s）且依赖
    # 用户自备的 fpcalc + API key，不能替用户做这个决定。
    dedup_include_acoustid: bool = False
    #: 数据源顺序（逗号分隔的源键）。**空串 = 用内置默认顺序**，与改动前完全一致。
    #:
    #: 为什么不把默认顺序直接写进字段默认值：旧配置文件里没有这个键，空串自然
    #: 回退到代码里的 DEFAULT_*_ORDER；而如果默认值写成 "netmusic,..."，将来调整
    #: 默认顺序时，所有老用户的配置会被冻结在旧顺序上，永远跟不上。
    metadata_source_order: str = ""
    lyrics_source_order: str = ""
    cover_source_order: str = ""
    #: 被禁用的源键（逗号分隔）。
    #:
    #: 与「顺序」分开是必须的：产品要求「禁用后不进自动接力链，但手动『重新匹配』
    #: 仍可选」。只靠从顺序里删掉无法表达「这个源被我关掉了但没被忘记」。
    metadata_sources_disabled: str = ""
    lyrics_sources_disabled: str = ""
    cover_sources_disabled: str = ""
    dedup_keep_rule: str = "quality"          # quality / space / path

    # ---- 界面 ----
    theme: str = "深空"                     # 主题名（见 ui/theme.THEMES）
    language: str = "zh_CN"                 # 界面语言（见 ui/i18n.LOCALES）
    ui_font: str = "noto"                   # 界面字体 id（见 ui/fonts.UI_CHOICES）
    mono_font: str = "jetbrains"            # 数据字体 id（见 ui/fonts.MONO_CHOICES）
    font_scale: float = 1.0                 # 字号倍率 0.85 ~ 1.35
    column_widths: list[int] = field(default_factory=list)   # 列表列宽（退出时保存）
    hidden_columns: list[int] = field(default_factory=list)  # 隐藏的列索引
    sort_column: int = -1                   # 排序列（-1 = 不排序）
    sort_order: int = 0                     # 0 升序 / 1 降序
    view_state_saved: bool = False          # 是否已有保存过的列布局
    cleanup_include_suspect: bool = True   # 清理时是否包含「疑似」项
    # 关闭主窗口的行为：tray=收缩到托盘（音乐继续播，默认）/ quit=完整退出。
    # 老 config.json 没有这个键时走 dataclass 默认值，不需要迁移脚本。
    ui_close_action: str = "tray"
    #: 主界面整窗不透明度（10–100，100 = 完全不透明，默认 95）。
    #: 由品牌条右侧滑杆驱动，松手即落盘；旧配置没有该键时走默认值。
    ui_opacity: int = 95

    # ---- 文件夹封面 ----
    ensure_folder_cover: bool = True       # 处理完成后每个文件夹至少一张 cover（专辑封面→歌手照片）

    # ---- 播放（v1.6，架构文档第七节）----
    # 默认值就是产品定稿：共享输出、采样率跟随、DSP 全旁路、软件音量 0 dB 旁路、
    # 播放相关标签写回关。字段追加靠 from_dict 的白名单自动兼容旧 config.json，
    # 不需要迁移脚本。
    #
    # 这里刻意**不** import player.constants：依赖方向规定 core 不认识 player
    # （架构文档 2.3），所以字符串/数值默认值在此按字面量写，与
    # player/constants.py 的常量保持一致由测试守护。
    playback_enabled: bool = True                  # 播放功能总开关（关=隐藏播放条与入口）
    playback_bar_visible: bool = True              # 播放条显示（折叠态 56 px 单行）
    playback_signal_panel_visible: bool = False    # 信号路径面板展开态
    playback_auto_lyrics: bool = True              # 播放时自动联网匹配歌词（单次请求，不写盘）
    # 默认 **MME** 而不是 WASAPI：Windows 共享模式的 WASAPI 只接受系统混音格式
    # （本机实测 48000），44.1 kHz 源必然被重采样，与「采样率跟随」的核心承诺冲突；
    # MME/DirectSound 同一物理设备实测可接受 44100/48000/88200/96000/176400/192000，
    # 186 ms 上报延迟对音乐播放可接受。想独占/低延迟可自行切 WASAPI 并在面板看到回退标注。
    playback_output_backend: str = "mme"           # mme/directsound/wasapi/wdmks
    playback_exclusive: bool = False               # WASAPI 独占（v1.6 布尔旧值，v1.7 起是镜像）
    # ---- 独占输出（v1.7）----
    # 三档模式才是真语义；`playback_exclusive` 保留为镜像（面板/会话兼容）。
    # 这里同样不 import player.constants（core 不认识 player），字符串字面量与
    # `OutputMode` 的一致性由测试守护。
    # Q9 拍板：默认走**宽松独占**（44.1k 不再被系统混音到 48k）。
    # 三条缓解配套：首次启动弹一次说明、弹窗内可一键改回共享、面板显式标注当前模式。
    playback_output_mode: str = "shared"           # shared / exclusive / exclusive_strict（首次默认共享）
    playback_exclusive_fallback: str = "auto"      # auto / ask / never（回退策略，auto 也必留痕）
    playback_release_on_pause: bool = True         # 暂停即释放设备（Q3 定稿：默认释放）
    playback_strict_require_int: bool = True       # 严格独占强制整数通路（Q6/DSP 全旁路）
    playback_device_probe_cache: dict = field(default_factory=dict)  # 能力矩阵缓存
    playback_device: str = ""                      # 设备名，空 = 系统默认
    playback_follow_source_rate: bool = True       # 采样率跟随
    playback_dsd_pcm_rate: int = 176400            # DSD→PCM 目标率（88.2k/176.4k/352.8k）
    # ---- DSD DoP 直出（v1.8.1）----
    #: 允许 .dsf/.dff 位流直读并用 DoP 直出（DSD64→176.4k、DSD128→352.8k）。
    #: 载体率打不开时**回退** PCM（ffmpeg + ``playback_dsd_pcm_rate``），并在
    #: 信号路径 `decode` 级标 FALLBACK —— 默认开，因为「能直出就直出」是本版承诺。
    playback_dsd_dop: bool = True
    #: ASIO 首次可用的一次性提示是否已展示（PRD：首次检测到 ASIO **不自动切换**
    #: 后端，只提示一次；切换权始终留给用户）。与 ``playback_exclusive_notice_shown``
    #: 同一套路，旧配置没有该键时走默认值 False（即提示还没出现过）。
    playback_asio_note_seen: bool = False
    playback_bit_perfect: bool = False             # 位完美模式（强制率/位深=源 + 0 dB + 空 DSP）
    playback_volume_mode: str = "bypass"           # bypass（固定 0 dB）/ software（浮点音量）
    playback_volume_db: float = 0.0                # 软件音量 dB，-60 视为静音
    playback_block_frames: int = 1024              # 回调块帧数
    playback_buffer_ms: int = 80                   # 目标缓冲深度（40 为下限）
    playback_dsp_bypass: bool = True               # 全局直通
    playback_eq_enabled: bool = False              # EQ 模块启用（与 bypass 互斥）
    playback_eq_gains: list[float] = field(default_factory=lambda: [0.0] * 31)      # 31 段增益 dB（1/3 倍频程）
    playback_eq_preset: str = "flat"               # flat/custom/A/B
    playback_eq_snapshot_a: list[float] = field(default_factory=lambda: [0.0] * 31)  # A/B 快照 A
    playback_eq_snapshot_b: list[float] = field(default_factory=lambda: [0.0] * 31)  # A/B 快照 B
    #: 用户自定义 EQ 预设：``名称 -> 31 个 dB 值``。
    #: 旧配置没有该字段也不会崩：``Settings.load`` 只接受 dataclass 已知字段。
    playback_eq_custom_presets: dict[str, list[float]] = field(default_factory=dict)
    playback_gapless: bool = True                  # 同规格无缝续写
    playback_crossfade_sec: float = 0.0            # 交叉淡变秒数（0=关，1–10 s，与无缝互斥）
    playback_ramp_ms: int = 5                      # 切歌/暂停/seek 斜坡（1–5 ms）
    playback_mode: str = "sequential"              # sequential/shuffle/repeat_one/repeat_all
    playback_downmix_stereo: bool = False          # 多声道下混为 2.0
    playback_int_pipeline: bool = False            # 整数通路优先（音量旁路且无 DSP 时生效）
    playback_restore_session: bool = True          # 启动恢复队列/位置/模式/设备/音量
    playback_restore_position: bool = True         # 恢复时回到上次毫秒位置
    playback_lyrics_offset_ms: int = 0             # 歌词偏移（会话内的值优先）
    playback_writeback_tags: bool = False          # 播放相关写回标签（默认关）
    playback_exclusive_notice_shown: bool = False  # 独占首次说明是否已弹
    playback_mini_bar: bool = False                # 迷你条开关（弹性项）
    playback_mini_opacity: int = 80               # 迷你条不透明度（10–100，100=不透明）

    # ---- 曲库（v1.6）----
    library_roots: list[str] = field(default_factory=list)   # 曲库根目录（取代零散 last_folder）
    library_autoload: bool = True                            # 启动自动载入上次曲库
    library_recent_sort: bool = True                         # 启用「最近播放」排序键

    # ---- 书写体统一 ----
    unify_artist_script: bool = True       # 同目录艺术家名字统一为简体（简繁不混搭）

    # ---- 其他 ----
    offline_mode: bool = False
    last_folder: str = ""

    # ------------------------------------------------------------ 存取

    def backup_dir(self) -> Path:
        """备份根目录（``Path`` 对象）。

        配置里存的是字符串 ``backup_root``，空串表示「用系统默认位置」。
        这层转换刻意不写进 ``__post_init__``：默认目录依赖 ``paths`` 模块，而 ``paths`` 在测试里会被 monkeypatch 换掉 —— 每次用的时候现算，测试才能各用各的临时目录。
        """
        if self.backup_root.strip():
            return Path(self.backup_root)
        return paths.default_backup_dir()

    def conflict(self) -> ConflictMode:
        """把字符串 ``conflict_mode`` 解析成 ``ConflictMode`` 枚举。

        ``ValueError`` 回退到 ``FILL_EMPTY_ONLY``：配置文件可能来自更老的版本，里面写着已下线的模式名；直接抛异常会让「打开软件」这个动作失败，而回退只是策略保守一点（只填空字段，不覆盖已有值），无数据风险。
        """
        try:
            return ConflictMode(self.conflict_mode)
        except ValueError:
            return ConflictMode.FILL_EMPTY_ONLY

    def lyrics_mode_enum(self) -> LyricsMode:
        """把字符串 ``lyrics_mode`` 解析成 ``LyricsMode`` 枚举。

        回退值是 ``SIDECAR``（写旁边文件）而不是内嵌：内嵌写入会改动音频文件本身，是个不可逆的副作用，配置读不懂时宁可保守 —— 只在旁边生成 ``.lrc``。
        """
        try:
            return LyricsMode(self.lyrics_mode)
        except ValueError:
            return LyricsMode.SIDECAR

    def to_dict(self) -> dict[str, Any]:
        """导出成纯 dict（``dataclass`` 的浅拷贝语义）。

        直接 ``asdict`` 而不做字段白名单：``save`` 前已经过 ``_normalize_*`` 钳制，而 ``from_dict`` 又只认 ``fields(cls)`` 里的名字，多出来的键会在读回时被静默丢弃 —— 所以这里不需要再筛一遍。
        """
        return asdict(self)

    #: EQ 曲线字段（长度必须等于段数；31 段 1/3 倍频程）
    EQ_GAIN_FIELDS: ClassVar[tuple[str, ...]] = (
        "playback_eq_gains",
        "playback_eq_snapshot_a",
        "playback_eq_snapshot_b",
    )
    #: EQ 段数。这里不 import player.constants（core 不认识 player），
    #: 与 `EQ_BANDS_HZ` 的长度一致性由测试守护。
    EQ_BAND_COUNT: ClassVar[int] = 31

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Settings":
        """从 dict 还原设置，并做全部迁移与钳制。

        **只认同名字段**（``known`` 集合过滤）：配置文件是用户可见的 JSON，手改时可能写进任意键，``setattr`` 无脑赋值会把奇怪属性挂到实例上，后续 ``asdict`` 又会把它写回文件，越滚越大。

        四段迁移/钳制，顺序有讲究：

        1. **v1.6→v1.7 独占迁移**：老配置只有布尔 ``playback_exclusive``。值为真而模式仍是默认 ``shared`` 时升级成 ``exclusive`` —— 不迁移等于用户升级后独占设置凭空丢失。
        2. **EQ 段数迁移**：老配置是 10/20 段，现在固定 31 段（1/3 倍频程）。补零/截断后旧曲线形状会变（这是升级的既定代价），但长度对不上会让面板与 DSP 直接崩，比曲线走形严重得多。
        3. ``_normalize_playback()``：缓冲深度、DSD 目标率等直接决定「有没有声音」，必须在进引擎前收敛 —— 配置文件会被手改、会被别的机器带来。
        4. ``_normalize_dedup()``：阈值写成 ``3.0`` / ``-1`` / ``"abc"`` 时必须折回可用区间，否则整档去重静默失效（不报错，只是永远判不出来）。

        全程原地修改后返回 ``instance``，不复制 —— 这是构造路径，没人持有旧对象。
        """
        known = {f.name for f in fields(cls)}
        clean = {k: v for k, v in (data or {}).items() if k in known}
        instance = cls()
        for key, value in clean.items():
            setattr(instance, key, value)
        # v1.6 → v1.7 迁移：老配置只有布尔 `playback_exclusive`。
        # 布尔为真而模式仍是默认值时，视为「宽松独占」，否则升级后用户的独占设置会凭空丢失。
        if instance.playback_exclusive and instance.playback_output_mode == "shared":
            instance.playback_output_mode = "exclusive"
        # EQ 迁移：老配置里的 10/20 段值一律补零到当前的 31 段（1/3 倍频程）。
        # 频点整体替换后旧曲线的形状会变（这是用户主动升级的预期），但至少长度
        # 与「31 段」契约自洽，且面板/DSP 不会因长度不符而崩。
        for name in cls.EQ_GAIN_FIELDS:
            setattr(instance, name, cls._normalize_eq_gains(getattr(instance, name, None)))
        # 播放参数范围钳制：界面滑块本身不会越界，但配置文件会被手改、也会被
        # 旧版本/别的机器带过来。这些值直接决定音频链路（缓冲深度过低必然欠载、
        # DSD 目标率非法会让解码器起不来），必须在进入引擎前收敛。
        instance._normalize_playback()
        # 输出模式迁移：老版本默认独占用完会写 "exclusive"；这里保留用户的显式
        # 选择，但对**没有** playback_output_mode 键的全新/老配置维持默认 shared。
        # （dataclass 默认值已是 shared，无需额外动作；显式 exclusive 不覆盖。）
        # 去重参数钳制：这些值直接决定 D2 判同的召回与误报，手改配置写成
        # 3.0 / -1 / "abc" 时必须收敛到可用区间，否则整档 D2 静默失效。
        instance._normalize_dedup()
        return instance

    #: 保留策略白名单。core 不认识 ui，字面量与 `core.dedup.KEEP_RULES` 的
    #: 一致性由测试守护（这里不 import dedup，避免 config 依赖指纹算法模块）。
    DEDUP_KEEP_RULES: ClassVar[tuple[str, ...]] = ("quality", "space", "path")

    def _normalize_dedup(self) -> None:
        """把去重参数折进安全区间（原地修改）。"""
        self.dedup_fingerprint_seconds = _clamp_int(
            self.dedup_fingerprint_seconds, 5, 60, 20
        )
        self.dedup_fingerprint_segments = _clamp_int(
            self.dedup_fingerprint_segments, 1, 5, 3
        )
        self.dedup_similarity_threshold = _clamp_float(
            self.dedup_similarity_threshold, 0.80, 0.995, 0.92
        )
        # 开关语义：配置文件里写着 "false" 时不能被 bool("false") 当成真
        self.dedup_cross_format = _clamp_bool(self.dedup_cross_format, True)
        self.dedup_include_suspect = _clamp_bool(self.dedup_include_suspect, False)
        # 旧配置里没有这个字段：_clamp_bool 对缺失/坏值一律回 False，
        # 正好是「D0 默认关」的语义，不需要额外迁移分支。
        self.dedup_include_acoustid = _clamp_bool(
            getattr(self, "dedup_include_acoustid", False), False)
        if str(self.dedup_keep_rule) not in self.DEDUP_KEEP_RULES:
            self.dedup_keep_rule = "quality"

    @classmethod
    def _normalize_eq_gains(cls, values: Any) -> list[float]:
        """把任意输入折成恰好 ``EQ_BAND_COUNT`` 个浮点（超出截断、不足补零）。"""
        result: list[float] = []
        for raw in list(values or [])[: cls.EQ_BAND_COUNT]:
            try:
                result.append(float(raw))
            except (TypeError, ValueError):
                result.append(0.0)
        while len(result) < cls.EQ_BAND_COUNT:
            result.append(0.0)
        return result

    #: DSD→PCM 允许的目标采样率（与面板下拉一致）
    DSD_PCM_RATES: ClassVar[tuple[int, ...]] = (88200, 176400, 352800)

    def _normalize_playback(self) -> None:
        """把播放参数折进安全区间（原地修改）。

        这些字段直接喂给 PortAudio / FFmpeg，越界值不是"显示不对"而是
        "没声音"或"爆音"，所以只能在这里拦，不能指望调用方各自校验。
        """
        self.playback_buffer_ms = _clamp_int(self.playback_buffer_ms, 40, 500, 80)
        self.playback_block_frames = _clamp_int(self.playback_block_frames, 128, 8192, 1024)
        self.playback_ramp_ms = _clamp_int(self.playback_ramp_ms, 1, 5, 5)
        self.playback_volume_db = _clamp_float(self.playback_volume_db, -60.0, 12.0, 0.0)
        self.playback_crossfade_sec = _clamp_float(
            self.playback_crossfade_sec, 0.0, 10.0, 0.0
        )
        self.playback_dsd_pcm_rate = _clamp_int(
            self.playback_dsd_pcm_rate, 0, 10**9, 176400
        )
        if self.playback_dsd_pcm_rate not in self.DSD_PCM_RATES:
            self.playback_dsd_pcm_rate = 176400
        if str(self.playback_volume_mode) not in ("bypass", "software"):
            self.playback_volume_mode = "bypass"
        if str(self.playback_output_mode) not in ("shared", "exclusive", "exclusive_strict"):
            self.playback_output_mode = "shared"
        if str(self.playback_mode) not in (
            "sequential", "shuffle", "repeat_one", "repeat_all"
        ):
            self.playback_mode = "sequential"
        # v1.8.1 的两个新字段：都是开关语义，但它们决定的是**音频链路走哪条**
        # （DoP 直出 vs 回退 PCM），手改配置写成 "false" 时不能被当成真值。
        self.playback_dsd_dop = _clamp_bool(self.playback_dsd_dop, True)
        self.playback_asio_note_seen = _clamp_bool(self.playback_asio_note_seen, False)
        # 采样率跟随与位完美都关掉时，重采样目标就是输出设备的率（由设备决定），
        # 这里没有可钳制的字段；列出了是为了说明"为什么别的字段没写在这里"。

    def save(self, path: Optional[Path] = None) -> None:
        """写盘（原子替换）。

        先写 ``.json.tmp`` 再 ``os.replace``：``os.replace`` 在同一文件系统内是原子操作，中途断电/崩溃只会留下临时文件，目标文件要么是旧的完好版本、要么是新的完好版本，**不会出现半截 JSON**。
        直接覆写的话，写到一半崩溃就会让配置文件变成空文件，下次启动全部设置归零。

        ``ensure_ascii=False``：中文路径与艺术家名要可读，用户会打开这个文件手改。
        """
        target = path or paths.config_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "Settings":
        """读盘。任何失败都返回一份默认设置。

        ``OSError``（文件不存在/权限不足）与 ``JSONDecodeError``（手改写坏）合并处理：这两种情况对调用方是同一件事 —— 「没有可用配置」。
        启动路径上抛异常等于软件打不开，而丢设置是可以接受的降级。

        注意这里**不备份坏文件**：坏配置留在原地，用户还能自己去修；悄悄改名挪走反而让人找不到它为什么「设置全丢了」。
        """
        target = path or paths.config_path()
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            return cls.from_dict(data)
        except (OSError, json.JSONDecodeError):
            return cls()


# ---------------------------------------------------------------- 预设方案


class PresetStore:
    """整套配置的命名预设，一键切换不同曲库的处理方案。"""

    def __init__(self, path: Optional[Path] = None):
        """建预设仓库并立即载入现有预设。

        ``_load`` 在构造期跑：预设列表要在界面打开前就绪（下拉框要用），而且它只读一个小 JSON，惰性加载省不下什么。
        """
        self.path = path or paths.presets_path()
        self._data: dict[str, dict[str, Any]] = self._load()

    def _load(self) -> dict[str, dict[str, Any]]:
        """读预设文件；坏文件当作空预设集。

        ``isinstance(raw, dict)`` 这层判断不是多余：文件内容可能是合法的 JSON 数组或字符串（用户手改、或别的程序写过），``self._data[name] = ...`` 在 list 上会 ``TypeError``。
        读失败一律返回 ``{}`` —— 预设丢了不影响主功能，比启动失败好。
        """
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _flush(self) -> None:
        """整表写回预设文件。

        每次增删改都全量重写，没有增量更新：预设文件只有几 KB，而增量写要处理并发与半坏状态，得不偿失。
        这里不做原子替换（不像 ``Settings.save``）—— 预设是用户主动操作触发的、低频、且丢了可以重建，简单覆写够用。
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def names(self) -> list[str]:
        """预设名列表（已排序）。

        ``sorted`` 是为了让下拉框顺序稳定 —— 按 dict 插入序展示的话，存过新预设后菜单顺序会变，用户找不到上次点的那一项。
        """
        return sorted(self._data)

    def save(self, name: str, settings: Settings) -> None:
        """保存/覆盖一个命名预设。

        同名直接覆盖（不做「已存在」确认）：确认逻辑属于界面层，这里只管落盘。存的是 ``to_dict()`` 快照而非引用 —— 否则之后改设置会把已保存的预设一起改掉。
        """
        self._data[name] = settings.to_dict()
        self._flush()

    def load(self, name: str) -> Optional[Settings]:
        """按名字取出预设并还原成 ``Settings``。

        名字不存在时返回 ``None`` 而不是默认设置：调用方需要区分「预设不存在」（该提示用户）与「预设存在但内容为空」。
        ``if data`` 顺带挡掉空 dict —— 空预设还原出来的就是全默认值，当作「不存在」处理更符合预期。
        """
        data = self._data.get(name)
        return Settings.from_dict(data) if data else None

    def delete(self, name: str) -> bool:
        """删除预设，返回是否真的删掉了。

        返回布尔而非静默：界面要据此决定是否刷新列表、是否提示「没有这一项」。
        """
        if name in self._data:
            del self._data[name]
            self._flush()
            return True
        return False
