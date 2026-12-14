"""主窗口：品牌条 + 数据卡片 + 曲目表格 + 参数面板 + 运行日志。"""

from __future__ import annotations

import os

import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QEvent, QItemSelectionModel, QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QIcon,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStatusBar,
    QSystemTrayIcon,
    QTabWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..core import lyrics as lyrics_mod
from ..core import rename as rename_mod
from ..core import report as report_mod
from ..core.config import PresetStore, Settings
from ..core.logging_setup import add_listener, remove_listener
from ..core.model import Tags, Track, TrackStatus
from ..core.playlists import PlaylistStore
from ..core.task_store import (
    ITEM_FAILED,
    ITEM_PENDING,
    TaskRecord,
    TaskStore,
    apply_statuses,
    refresh_staleness,
)
from ..pipeline.processor import BatchOptions
from . import density, fonts, i18n, theme
from .backdrop import BackdropWidget
from .delegate import TrackDelegate
from .dialogs import (
    BatchTagEditDialog,
    CandidateDialog,
    CommandPaletteDialog,
    RenamePreviewDialog,
    TagEditDialog,
)
from .health import HealthDialog
from .inspector import InspectorPanel
from .mini_player import MiniPlayerWindow
from .player_bar import PlayerBar, format_mmss
from .playlist_dialog import PlaylistDialog
from .player_bridge import PlayerBridge
from .player_eq import PlayerEqPanel
from .player_lyrics import PlayerLyricsPanel
from .player_signals import PlayerSignalsPanel
from .settings_panel import SettingsPanel
from .track_model import (
    COLUMNS,
    HIDDEN_BY_DEFAULT,
    STRETCH_COLUMN,
    TrackFilterProxy,
    TrackTableModel,
)
from .widgets import (
    UI_OPACITY_DEFAULT,
    UI_OPACITY_MAX,
    UI_OPACITY_MIN,
    BrandBar,
    ElidedPushButton,
    EmptyState,
    SearchInput,
    SectionHeader,
    StatCard,
)
from .worker import (
    AuthenticityWorker,
    CoverWorker,
    DedupScanWorker,
    MatchPreviewWorker,
    ProcessorWorker,
    ScanWorker,
    SplitCueWorker,
)

log = logging.getLogger(__name__)

LEVEL_COLORS = {
    "ERROR": theme.BAD,
    "CRITICAL": theme.BAD,
    "WARNING": theme.WARN,
    "INFO": theme.FG_DIM,
    "DEBUG": theme.FG_MUTE,
}

#: 「添加文件」对话框过滤器；SACD ISO 是光盘镜像，单列一类便于用户找到
AUDIO_FILE_FILTER = (
    "音频 (*.flac *.ape *.wav *.wv *.tta *.m4a *.dsf *.dff *.iso *.mp3 *.aac *.ogg *.opus);;"
    "SACD 镜像 (*.iso);;所有文件 (*.*)"
)


#: ``_asio_reason_text()`` 的进程内缓存。
#:
#: 空壳 ASIO 驱动（驱动残留、硬件已拔）的一次探测要等 **0.7~1.1 秒**甚至更久
#: （驱动侧超时，见 ``devices.py`` 里关于空壳驱动的说明）。这段文案在启动装配、
#: 桥接启动、设备变化三处都会刷新，不缓存的话用户每次启动都要为一句 tooltip
#: 白等；而且同一份信息 ``_asio_present()`` 早就缓存过了，旁边再探一次纯属重复。
#:
#: ``None`` 表示"尚未探测"；**空串是有效结果**（ASIO 可用、无需提示），所以判断
#: 必须用 ``is None``，不能用真值判断 —— 否则空串会被当成"没探过"，永远重探。
_ASIO_REASON_CACHE: Optional[str] = None


def clear_asio_reason_cache() -> None:
    """清空 ASIO 原因文案的进程内缓存（**测试与热插拔专用**）。

    为什么必须有这个显式入口而不是"靠缓存自己过期"：用例会 patch
    ``asio_unavailable_reason`` / ``asio_usable_device`` 来造各种分支，若不先
    清缓存就会读到上一个用例留下的值 —— 那种失败与用例本身毫无关系，极难排查。
    热插拔后同样需要它：设备表变了，旧结论不再可信。
    """
    global _ASIO_REASON_CACHE
    _ASIO_REASON_CACHE = None


def _asio_reason_text(refresh: bool = False) -> str:
    """ASIO 不可用的**可行动原因**文案（可用时返回空串）。

    ``refresh=True`` 强制重探并覆盖缓存：只在设备表变化（热插拔 / 换后端）
    这类「旧结论可能已失效」的场景使用。默认走缓存。

    为什么"灰掉"还不够、非要说原因（设计 R2 措辞）：四种情况四种修法 ——
    用户自己 ``--no-asio`` 关的 → 去掉参数重启；包体缺
    ``libportaudio64bit-asio.dll`` → 重启一百次也没用，得换安装包；
    构建本身没有 ASIO → 只能等新版；驱动装了但**探测不通过**（被其它程序
    独占 / 参数全不支持）→ 关掉占用它的程序或重启声卡驱动。

    写成模块级函数而不是方法：若干界面用例用最小替身混入 ``MainWindow`` 的
    个别方法，能力查询不该逼它们再造一个属性。
    """
    global _ASIO_REASON_CACHE
    if _ASIO_REASON_CACHE is not None and not refresh:
        return _ASIO_REASON_CACHE

    def _remember(text: str) -> str:
        """写入缓存并返回，避免每个分支都写一遍赋值。"""
        global _ASIO_REASON_CACHE
        _ASIO_REASON_CACHE = text
        return text

    try:
        from ..player import devices as dev_mod  # 局部导入：只在这里需要

        reason = dev_mod.asio_unavailable_reason()
    except Exception:  # noqa: BLE001 - 原因查询失败不该影响界面
        log.debug("查询 ASIO 不可用原因失败", exc_info=True)
        return _remember("")
    if reason == "switched_off":
        return _remember(i18n.tr("dev_asio_switched_off"))
    if reason == "load_failed":
        return _remember(i18n.tr("dev_asio_load_failed"))
    if reason == "" and dev_mod.backend_present("asio"):
        # 构建与开关都没问题、还是不可用 → 就是"枚举得到但探测不通过"这一种了
        try:
            if dev_mod.asio_usable_device() is None:
                return _remember(i18n.tr("dev_asio_probe_failed"))
        except Exception:  # noqa: BLE001 - 探测失败本身就用探测失败文案
            return _remember(i18n.tr("dev_asio_probe_failed"))
    return _remember("")


#: 功能区（八列按钮区）高度上限，单位 px。
#:
#: 这个数字是布局的硬约束，不是美观偏好：1040×720 最小窗下，纵向空间被
#: 品牌栏 / 功能区 / 统计卡 / 播放条 / 状态栏 / 筛选行分完之后，留给曲库
#: 表格的预算只够 3 行。实测扫描（每次 +4px 重排、数 visibleRegion 里的行）：
#: 功能区 ≤ 102px 时表格 3 行，106px 起掉到 2 行。当前八列 × 每列 ≤2 个
#: = 85px，留 17px 余量。任何改动若让功能区超过这个值，都会悄悄吃掉表格行。
MIN_ACTION_BAR_HEIGHT_OK = 102


def initial_window_height(available_height: int, platform_name: str) -> int:
    """默认启动高度：1080p 屏给到「不再顶满屏」的舒适高度。

    * ``offscreen``（自动化测试）固定 880，避免影响既有几何基线；
    * 可用高度 ≥ 900（1080p 等）：``min(880, avail-160)``，占 1080p 可用区
      的 85%，不再一打开就近乎全屏；
    * 可用高度 < 900（768p 笔记本等）：``min(880, avail)``，整窗不超出屏幕；
    * 最后 ``max(720, ...)`` 兜底，任何情况下不低于最小窗口高度。

    为什么封顶是 880 而不是 1000
    ---------------------------
    原值 1000 在 1080P（可用高 1040）下占 96%，用户投诉「打开太大」。但单纯
    压高度会毁掉曲库行数（1000 高 10 行 → 880 高只剩 7 行），所以高度下调必须
    与 ``density`` 的 0.88 几何压缩**同时**生效 —— 两者一起才既"窗口变小"又
    "行数不掉"。

    offscreen 原本就固定 880，现在与 1080P 真机的默认值完全一致，这是刻意的：
    测试基线与真机默认对齐，像素断言守的就是用户真实看到的那个布局。
    """
    if platform_name == "offscreen":
        return 880
    if available_height >= 900:
        return max(720, min(880, available_height - 160))
    return max(720, min(880, available_height))


class LogBridge(QObject):
    """把 logging 回调安全地转成 Qt 信号（回调可能来自工作线程）。"""

    message = Signal(str, str)


class MainWindow(QMainWindow):
    def __init__(self, settings: Settings):
        """建主窗口（构造完成后即处于可交互状态）。

        **顺序有硬性依赖，不能重排**：

        1. ``i18n.set_locale`` 最先 —— 后面每一处 ``tr()`` 都依赖它；
        2. ``fonts.configure`` 在**任何控件创建之前**：QSS 里的 ``font-family`` 与 ``app.setFont`` 都要吃掉这个全局状态，建完控件再配字体只能重刷一遍；
        3. ``_build_ui()`` → ``_init_shortcuts()`` → ``apply_theme()``：主题要在控件都建好之后应用（它遍历 ``_i18n_buttons`` 之类注册表）。

        十来个 worker 字段全部先置 ``None``：它们是「同一时刻只允许一个」的长任务句柄，在任何任务启动前必须存在，否则界面里那些 ``if self.worker: self.worker.cancel()`` 的判断会 ``AttributeError``。

        ``_log_bridge`` 的接线是「logging → Qt 信号」的桥：日志回调可能来自工作线程，直接碰控件会崩，必须绕一层信号让 Qt 自己排队到 GUI 线程。
        ``add_listener`` 放在构造末尾，保证日志控件（在 ``_build_ui`` 里建的）已经存在。

        ``_last_output_mode`` 记「上次保存生效的模式」，用于判断用户是否刚刚切到独占（需要弹一次说明）—— 存成快照而不是每次对比配置文件，因为配置在会话期间会被别处改动。
        """
        super().__init__()
        i18n.set_locale(getattr(settings, "language", "zh_CN") or "zh_CN")
        self.settings = settings
        # 上次「保存生效」的输出模式：用于判断用户是否刚刚切到独占（需要提醒）
        self._last_output_mode = str(
            getattr(settings, "playback_output_mode", "shared") or "shared"
        )
        # 字体必须在构建控件之前选好：QSS 里的 font-family 与全局字体都依赖它
        fonts.configure(settings.ui_font, settings.mono_font, settings.font_scale)
        app = QApplication.instance()
        if app is not None:
            app.setFont(fonts.ui_font(13))
        self.presets = PresetStore()
        self.playlists = PlaylistStore()
        #: 启动时要续跑的任务；扫描完成后才应用它（那时列表里才有对应行）。
        #: 不能在这里直接载入：Track 要由 ScanWorker 在工作线程里建，主线程
        #: 只负责把路径递进去。留成 None 也意味着"本次没有待续跑任务"。
        self._resume_record: Optional[TaskRecord] = None
        self.worker: Optional[ProcessorWorker] = None
        self.scan_worker: Optional[ScanWorker] = None
        self.revert_scan_worker: Optional[ScanWorker] = None
        self._revert_targets: list[Track] = []
        self._undo_stack: list[tuple[list[Track], list[Tags]]] = []
        self._match_workers: list[MatchPreviewWorker] = []
        self.auth_worker: Optional[AuthenticityWorker] = None
        self.dedup_worker: Optional[DedupScanWorker] = None
        self.cover_worker: Optional[CoverWorker] = None
        self.split_worker: Optional[SplitCueWorker] = None
        self._auth_stopped = False
        self._split_stopped = False
        self._dedup_stopped = False
        self._stat_cards: dict[str, StatCard] = {}
        self._i18n_buttons: dict[QPushButton, str] = {}
        self._i18n_labels: dict[QLabel, str] = {}
        self._i18n_stat_keys: dict[str, str] = {}

        self.model = TrackTableModel()
        self.proxy = TrackFilterProxy()
        self.proxy.setSourceModel(self.model)

        self._log_bridge = LogBridge()
        self._log_bridge.message.connect(self._append_log)
        self._log_listener = lambda level, msg: self._log_bridge.message.emit(level, msg)

        self.setWindowTitle("音序管家 · 音乐元数据批量处理")
        screen = QApplication.primaryScreen()
        avail_h = screen.availableGeometry().height() if screen is not None else 880
        self.resize(1420, initial_window_height(avail_h, QApplication.platformName()))
        self.setMinimumSize(1040, 720)
        self.setAcceptDrops(True)
        self._build_ui()
        self._init_shortcuts()

        self._refresh_stats()
        self.apply_theme(self.settings.theme, persist=False)
        add_listener(self._log_listener)
        self._append_log("INFO", f"日志目录：{self._log_dir_hint()}")
        if settings.offline_mode:
            self._append_log("WARNING", "当前为离线模式：仅做本地标签编辑、水印清理与重命名")

    # ------------------------------------------------------------ 布局

    @staticmethod
    def _initial_window_height(platform_name: str, available_h: int) -> int:
        """兼容入口（参数顺序为 平台/可用高）；策略本体在模块级函数。"""
        return initial_window_height(available_h, platform_name)

    def _build_ui(self) -> None:
        """搭整个界面骨架（品牌栏 / 功能区 / 统计卡 / 主分栏 / 底栏 / 状态栏）。

        纵向分区从 ``root`` 往下依次是：``brand_bar`` → ``body``（内含功能区、统计行、``QSplitter``、``player_bar``、底部三栏分割）→ 进度条。
        ``body`` 被 ``addWidget(body, 1)`` 拉伸，其余都是固定高 —— 窗口变高时多出来的空间全给曲库表格与底部面板。

        几处刻意的做法：

        * ``BackdropWidget`` 作为 ``centralWidget``（不是普通 ``QWidget``）：玻璃拟态背景要自绘，QSS 只能刷纯色；
        * **播放控件先建、再进页签**：``QTabWidget.addTab`` 会改父级，顺序反了会让别的引用拿不到；
        * ``QTimer.singleShot(0, ...)`` 延迟勾选面板开关：此刻面板还没显示，立即 ``setChecked`` 会被 Qt 用实际可见性覆盖回去；
        * ``splitter.setStretchFactor(0, 3)`` / ``(1, 2)``：窗口变宽时按 3:2 分配增量，曲库区始终占主导；
        * 底部三栏高度**不写死**，交给 ``_apply_adaptive_layout`` 按窗口高度自适应。

        状态栏三个 ``addPermanentWidget``（模式 / 输出设备 / DSD 徽标）放在右侧：左侧留给 ``status_hint``（操作提示），右侧是常驻状态 —— 这是系统状态栏的通行布局。
        """
        surface = BackdropWidget()
        surface.setObjectName("appSurface")
        self.surface = surface
        self.setCentralWidget(surface)

        root = QVBoxLayout(surface)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.brand_bar = BrandBar(f"{__version__}")
        root.addWidget(self.brand_bar)
        # 界面不透明度：拖动即时生效（整窗），松手才落盘
        self.brand_bar.opacityChanged.connect(self._on_ui_opacity)
        self.brand_bar.opacityReleased.connect(self._persist_ui_opacity)
        initial_opacity = self._stored_ui_opacity()
        self.brand_bar.set_opacity(initial_opacity)
        self._apply_ui_opacity(initial_opacity)

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(14, 10, 14, 8)
        body_layout.setSpacing(10)
        root.addWidget(body, 1)

        body_layout.addWidget(self._build_action_bar())
        body_layout.addLayout(self._build_stat_row())

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_table_area())

        self.settings_panel = SettingsPanel(self.settings)
        self.settings_panel.settingsChanged.connect(self._on_settings_changed)
        self.settings_panel.saved.connect(self._on_settings_saved)
        self.settings_panel.appearancePreviewChanged.connect(self._preview_appearance)
        self.settings_panel.outputDeviceRefreshRequested.connect(
            self._on_output_device_refresh
        )
        # 面板载入/换后端/换设备时都会发这个信号：DoP 能力只能由引擎回答，
        # 面板不碰 player。接不上也只是开关灰着（不会崩），所以无需判空。
        self.settings_panel.dopCapabilityRefreshRequested.connect(
            self._refresh_dop_state
        )

        self.inspector = InspectorPanel()
        self.inspector.editRequested.connect(self.edit_selected)
        self.inspector.spectrumRequested.connect(self.show_spectrum)

        # 播放相关控件先建好，再交给页签与布局（顺序反了会拿不到引用）
        self.player_bar = PlayerBar()
        self.player_lyrics = PlayerLyricsPanel(self.settings)
        self.player_eq = PlayerEqPanel()
        self.player_signals = PlayerSignalsPanel()

        self.right_tabs = QTabWidget()
        self.right_tabs.setDocumentMode(True)
        self.right_tabs.addTab(self.inspector, "详情")
        # v1.6.1 按用户反馈重构：队列并入主表格（表格即队列），歌词挪到底部
        # 与日志各占一半 —— 右侧只留「详情」「参数」，信息密度不挤占曲库区。
        self.right_tabs.addTab(self.settings_panel, "参数")
        self.right_tabs.setCurrentWidget(self.inspector)

        QTimer.singleShot(0, lambda: self.btn_toggle_panel.setChecked(True))
        splitter.addWidget(self.right_tabs)
        # 窗口变宽时按 3:2 分配增量（曲库区仍占主导），setSizes 只是初始比例
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([960, 460])
        body_layout.addWidget(splitter, 1)

        # v1.6.1 用户反馈：底部改「左中右三等分」—— 左运行日志 / 中歌词 /
        # 右信号路径。高度不再写死 190px，而是随窗口高度自适应（见
        # `_apply_adaptive_layout`）：最大化时底部跟着长，小窗时保表格 10 行。
        bottom = self._build_bottom_area()
        self._bottom_area = bottom
        body_layout.addWidget(self.player_bar)
        body_layout.addWidget(bottom)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.progress.setTextVisible(False)
        body_layout.addWidget(self.progress)

        self._enforce_table_min_height()
        self._apply_adaptive_layout()
        # 构造期宽度可能还是 0，这里先判一次；showEvent / resizeEvent 会再判。
        self._fit_filter_row()

        status = QStatusBar()
        status.setSizeGripEnabled(False)
        status.setFixedHeight(30)
        self.setStatusBar(status)
        self.status_hint = QLabel("拖入音频文件，或点击「添加文件夹」")
        status.addWidget(self.status_hint, 1)
        self.mode_label = QLabel("")
        self.mode_label.setObjectName("hint")
        status.addPermanentWidget(self.mode_label)
        # v1.8.1：状态栏常驻「当前输出设备」，与设置面板下拉、信号路径 device 级
        # 共用同一份事实（PRD P0-1 ①「三处一致且无残留项」）。
        self.device_label = QLabel("")
        self.device_label.setObjectName("hint")
        status.addPermanentWidget(self.device_label)
        # v1.8.1 P1-2：状态栏常驻 DSD 徽标（DoP 直出 = DSD；回退 PCM = DSD→PCM）。
        # 数据源与信号路径同源（engine 快照的 dsd 投影），不会出现两套说法。
        self.dsd_label = QLabel("")
        self.dsd_label.setObjectName("hint")
        self.dsd_label.setVisible(False)
        status.addPermanentWidget(self.dsd_label)

        self._setup_player()

    # ------------------------------------------------------------ 播放

    def _setup_player(self) -> None:
        """建桥、接线、按设置初始化、恢复会话（**不自动播放**）。

        ``PlayerBridge`` 是 UI 里唯一 import ``seqaudio.player`` 的类，其余面板
        全部只认信号与方法 —— 依赖方向保持单向（架构 2.3）。
        """
        self.player_bridge = PlayerBridge(self.settings, self)
        self.eq_dialog: Optional[QDialog] = None

        # 引擎事件 → 界面
        self.player_bridge.stateChanged.connect(self._on_player_state)
        self.player_bridge.trackChanged.connect(self._on_player_track)
        self.player_bridge.positionChanged.connect(self._on_player_position)
        self.player_bridge.durationChanged.connect(self._on_player_duration)
        self.player_bridge.errorRaised.connect(self._on_player_error)
        self.player_bridge.signalPathChanged.connect(self._on_player_signal)
        self.player_bridge.queueChanged.connect(self._on_player_queue)
        self.player_bridge.gapDetected.connect(self._on_player_gap)
        self.player_bridge.volumeChanged.connect(self.player_bar.set_volume)
        self.player_bridge.busyChanged.connect(self._on_player_busy)

        # 播放条 / 面板 → 引擎
        self.player_bar.playRequested.connect(self.player_toggle)
        self.player_bar.pauseRequested.connect(self.player_toggle)
        self.player_bar.stopRequested.connect(self._on_player_stop)
        self.player_bar.nextRequested.connect(self.player_next)
        self.player_bar.prevRequested.connect(self.player_prev)
        self.player_bar.seekRequested.connect(self.player_bridge.seek)
        self.player_bar.volumeChanged.connect(self._on_volume_dragged)
        if hasattr(self.player_bar.volume_slider, "doubleClicked"):
            self.player_bar.volume_slider.doubleClicked.connect(self._on_volume_reset)
        self.player_bar.modeChanged.connect(self._on_mode_changed)
        self.player_bar.collapseToggled.connect(self._on_bar_collapsed)
        self.player_bar.signalPanelToggled.connect(self.set_signal_panel_visible)
        # 最右侧的 EQ 按钮（取代了原来的「收起播放条」按钮）
        self.player_bar.eqRequested.connect(self.toggle_eq_panel)


        self.player_eq.gainsChanged.connect(self._on_eq_gains)
        self.player_eq.enabledChanged.connect(self._on_eq_enabled)
        self.player_eq.customPresetSaved.connect(self._on_eq_preset_saved)
        self.player_eq.customPresetDeleted.connect(self._on_eq_preset_deleted)

        # 初始状态（设置里的值，而不是硬编码默认）
        self.player_bar.set_volume(float(getattr(self.settings, "playback_volume_db", 0.0) or 0.0))
        self.player_bar.set_volume_mode(
            str(getattr(self.settings, "playback_volume_mode", "bypass") or "bypass")
        )
        self.player_bar.set_mode(str(getattr(self.settings, "playback_mode", "sequential")))
        self.player_signals.update_from({"signal_path": self.player_bridge.signal_snapshot()})
        self.player_eq.set_gains(
            list(getattr(self.settings, "playback_eq_gains", []) or [0.0] * 20)
        )
        self.player_eq.set_enabled(bool(getattr(self.settings, "playback_eq_enabled", False)))
        self.player_eq.set_custom_presets(
            dict(getattr(self.settings, "playback_eq_custom_presets", {}) or {})
        )
        # 设备下拉按当前后端过滤：否则同一物理设备会在 MME/DirectSound/WASAPI/
        # WDM-KS 下各出现一次，用户看到 20+ 条重复项（v1.8.0 反馈）。
        initial_backend = str(
            getattr(self.settings, "playback_output_backend", "mme") or "mme"
        )
        self.settings_panel.set_output_devices(
            self.player_bridge.list_output_devices(initial_backend), scoped=True
        )

        # 折叠按钮已按用户要求移除（原位置改为 EQ 按钮）。若沿用旧的
        # `playback_bar_collapsed` 配置，用户会卡在 32 px 且没有任何按钮能展开，
        # 所以这里**始终**按展开态启动；字段本身保留只为兼容旧配置文件。
        self.player_bar.set_collapsed(False)
        self.player_bar.setVisible(bool(getattr(self.settings, "playback_bar_visible", True)))

        self._restore_playback_session()
        self._attach_player_extras()
        self.player_bridge.start()
        # 热插拔轮询与 ASIO 可用性都在桥接层就绪之后：两者都要问设备表
        self._setup_device_watch()
        self._refresh_asio_state()
        self._refresh_dop_state()
        self._refresh_device_status()

    def _restore_playback_session(self) -> None:
        """启动恢复：只回填队列与位置，**不起播**（不打扰用户）。"""
        if not bool(getattr(self.settings, "playback_restore_session", True)):
            self._append_log("INFO", "已关闭「恢复上次播放」，本次从空队列开始")
            return
        report = self.player_bridge.restore_session(
            restore_position=bool(getattr(self.settings, "playback_restore_position", True))
        )
        if not report.get("restored"):
            return
        self._refresh_queue_panel()
        position = int(report.get("position_ms") or 0)
        self._append_log(
            "INFO",
            i18n.tr_format(
                "已恢复上次队列：{count} 首，第 {index} 首",
                count=report.get("count", 0),
                index=int(report.get("index", 0)) + 1,
            ),
        )
        if position > 0:
            self._append_log(
                "INFO",
                i18n.tr_format(
                    "已恢复到 {value}，按播放从该位置继续", value=format_mmss(position)
                ),
            )
        # 队列面板已并入主表格：只恢复引擎队列而不回填表格，用户看到的仍是空列表
        # （v1.7.1 反馈「每次关闭打开都是空的」）。表格为空时把上次队列扫回表格。
        restored_paths = [str(p) for p in (report.get("paths") or []) if str(p)]
        if restored_paths and not self.model.tracks():
            pending = [Path(p) for p in restored_paths if Path(p).exists()]
            if pending:
                self._append_log("INFO", f"正在恢复上次播放列表：{len(pending)} 首")
                QTimer.singleShot(0, lambda: self._start_scan(pending))

    # ---- 引擎事件槽 ----

    def _on_player_state(self, state: str) -> None:
        """引擎状态变化 → 同步主播放条、迷你条、品牌栏状态灯、信号路径。

        四个消费者必须**全部**同步，否则会出现「主条显示播放中、迷你条还在暂停」这种同一份事实两套说法的情况（R2「所见为真」）。
        ``getattr(self, "mini_player", None)`` 判空是必要的：迷你条是惰性创建的，用户没开过它时属性不存在。

        品牌栏的灯色分两档（PLAYING 用 CYAN、其余用 FG_DIM）：这是整窗唯一的「引擎在动」的全局指示，其余地方都是局部控件状态。

        末尾必刷信号路径：状态切换会改变 bypass/EQ 的实际生效情况，面板上的链路图必须跟着变。
        """
        self.player_bar.set_state(state)
        if getattr(self, "mini_player", None) is not None:
            self.mini_player.set_state(state)
        self.brand_bar.set_status(
            i18n.tr(f"play_state_{str(state).lower()}"),
            theme.CYAN if str(state) == "PLAYING" else theme.FG_DIM,
        )
        self._refresh_signal_panel()

    def _refresh_signal_panel(self) -> None:
        """信号路径面板跟随引擎最新快照刷新（设置变化/切歌/音量/热插拔共用）。

        **必须先 ``poll_now()`` 再 ``update_from()``**（设计 §1.1 采纳方案 a）。
        根因：``last_snapshot()`` 是上一次 100 ms 轮询的产物。切歌/换设备那一刻
        「新的 source/decode」还没轮到下一拍轮询，直接读旧快照会让面板继续显示
        上一曲的源与解码器 —— 面板说谎比不刷新更糟（R2「所见为真」）。

        成本可以忽略：``poll_now()`` 就是 ``engine.poll()``，纯内存的计数器同步
        加一次 ``to_dict()``（< 1 ms），而 GUI 线程本来每 100 ms 就在跑同一条路径。
        好处是一行改动覆盖全部 11 个触发点（三个引擎事件 + 6 处设置回调）。
        """
        bridge = getattr(self, "player_bridge", None)
        if bridge is None:
            return
        snapshot = bridge.poll_now() or None
        self.player_signals.update_from(snapshot)
        self._update_dsd_ui(snapshot)

    def _update_dsd_ui(self, snapshot) -> None:
        """DSD 徽标 + 音量滑块（PRD P1-1③ / P1-2）。

        数据源是引擎快照里的 ``dsd`` 投影（``engine._dsd_state``），与信号路径
        **同源同拍** —— 界面因此不可能出现「徽标说 DoP、信号链说回退」的两套
        说法。DoP 期间音量由驱动控制，滑块必须禁用并说明原因，否则用户看到的
        就是「能拖、拖了没效果」（R2「所见为真」的反面）。
        """
        dsd = dict((snapshot or {}).get("dsd") or {})
        dop_active = bool(dsd.get("active"))
        # ---- 状态栏徽标：DoP 直出显 DSD，回退显 DSD→PCM，非 DSD 隐藏
        label = getattr(self, "dsd_label", None)
        if label is not None:
            if dop_active:
                key = "status_badge_dsd_pcm" if bool(dsd.get("fallback")) else "status_badge_dsd"
                label.setText(i18n.tr(key))
                tip_parts = []
                dop_label = str(dsd.get("dop_label") or "")
                rate = int(dsd.get("dop_rate") or 0)
                if dop_label and rate:
                    tip_parts.append(f"{dop_label} · {rate / 1000:.1f} kHz")
                note = str(dsd.get("note") or "")
                if note:
                    tip_parts.append(note)
                label.setToolTip("；".join(tip_parts))
                label.setVisible(True)
            else:
                label.setVisible(False)
                label.setToolTip("")
        # ---- 音量滑块：主播放条与迷你条同一份事实
        for owner, attr, normal_tip in (
            (self, "player_bar", lambda: i18n.tr_text("音量")),
            (self, "mini_player", lambda: i18n.tr("ui_mini_volume")),
        ):
            slider = getattr(getattr(owner, attr, None), "volume_slider", None)
            if slider is None:
                continue
            if dop_active:
                slider.setEnabled(False)
                slider.setToolTip(i18n.tr("dev_dop_volume_note"))
            elif not slider.isEnabled():
                # 只在"我们禁用过"的恢复路径里改回常规提示，别打扰正常态
                slider.setEnabled(True)
                slider.setToolTip(normal_tip())

    def _on_player_track(self, track) -> None:
        """切歌：把当前曲目分发给主条 / 迷你条 / 歌词面板，并同步播放行标记。

        ``data["cover"] = self._cover_for(path)`` 这一步是**主条与迷你条的封面同源**的关键：两边都读同一个 ``cover`` 字节，所以永远显示同一张图，不会出现「主条有封面、迷你条画默认唱片」。

        ``dict(data)`` 浅拷贝再塞 ``cover``：引擎传来的 dict 可能是内部的共享对象，就地改会污染引擎侧的状态。

        三处连带刷新各有原因：

        * ``_sync_playing_row`` —— 表格里加粗/高亮的那一行要跟着走；
        * ``_refresh_signal_panel`` —— 声道数、采样率、解码器类型整体变了；
        * ``_refresh_dop_state`` —— DoP 开关的可用性取决于声道数（多声道不能 DoP）；
        * ``_refresh_device_status`` —— 采样率变化可能让设备被重新选择。

        注意这里**不重复调 ``poll_now``**：``_refresh_signal_panel`` 内部已经做了一次，同一拍 poll 两次纯属浪费（而且会让「同一帧里两次快照」出现细微不一致）。
        """
        data = track if isinstance(track, dict) else None
        if data:
            data = dict(data)
            data["cover"] = self._cover_for(data.get("path"))
        self.player_bar.set_track(data)
        if getattr(self, "mini_player", None) is not None:
            self.mini_player.set_track(data)
        self.player_lyrics.set_track(data)
        if getattr(self, "mini_player", None) is not None:
            self.mini_player.update_lyrics()
        self._sync_playing_row(data)
        # 切歌后声道/采样率/EQ 状态可能整体变化，信号路径必须跟着刷（反馈 2）。
        # 这里的 ``poll_now()`` 已经收进 ``_refresh_signal_panel()`` 内部，
        # 不再重复调用（同一拍里 poll 两次纯属浪费）。
        self._refresh_signal_panel()
        self._refresh_dop_state()   # 声道数可能变了：DoP 开关要跟着重算
        self._refresh_device_status()

    def _on_player_position(self, position: int) -> None:
        """播放位置回报（约每 100 ms 一次）→ 主条 / 迷你条 / 歌词三处同步。

        总时长取自 ``last_snapshot()`` 而**不用**参数：位置信号本身只带 position，而总长在切歌后可能变（CUE 子轨、变长文件）。用上一拍快照里的值比在这里再问一次引擎便宜，而它最多陈旧 100 ms —— 对进度条显示完全够。

        每 100 ms 都调 ``update_lyrics()``：歌词高亮是靠「当前行号」驱动的，必须跟着位置走。它内部只做三次 ``setText``，成本可以忽略。
        """
        snapshot = self.player_bridge.last_snapshot()
        total = int(snapshot.get("duration_ms") or 0)
        self.player_bar.set_position(int(position), total)
        if getattr(self, "mini_player", None) is not None:
            self.mini_player.set_position(int(position), total)
        self.player_lyrics.set_position(int(position))
        if getattr(self, "mini_player", None) is not None:
            self.mini_player.update_lyrics()

    def _on_player_duration(self, duration: int) -> None:
        """总时长单独变化时重刷进度（不重置当前位置）。

        位置从**滑杆当前值**反推而不是读自己的缓存：用户可能刚拖过滑杆，缓存里还是旧值。
        ``if self.player_bar.progress.maximum() else 0`` 兜住「最大值仍是 0」（刚切歌、还没设范围）的情况，避免拿到一个无意义的滑杆值。

        严格说这个信号在多数情况下与 ``positionChanged`` 重复，但解码器对某些格式（VBR MP3）会在播到中途才确定总长，那时只有这个信号会发。
        """
        position = int(
            self.player_bar.progress.value() if self.player_bar.progress.maximum() else 0
        )
        self.player_bar.set_position(position, int(duration))
        if getattr(self, "mini_player", None) is not None:
            self.mini_player.set_position(position, int(duration))

    def _on_player_error(self, message: str) -> None:
        """引擎报错：写日志、更新状态提示、必要时走「设备丢失」流程。

        ``if text`` 挡掉空消息：引擎可能发一个空字符串表示「错误但没细节」，往状态栏写空串等于把上一条有用提示擦掉。

        设备丢失走单独分支（``_on_device_lost``）而不是就地处理：那个流程要做「回落系统默认设备 + 提示一次 + 不自动续播」，和普通报错完全不同。判据是**文本匹配**而非异常类型 —— 见 ``_is_device_lost_text`` 的说明（ui 层不 import player 的异常类）。
        """
        text = str(message or "").strip()
        if text:
            self._append_log("ERROR", text)
            self.status_hint.setText(text)
            if self._is_device_lost_text(text):
                # 拔出正在播放的设备：≤2 s 转 stopped 由引擎侧完成，这里只负责
                # 「提示一次 + 回落系统默认」（PRD P0-1 ②，不自动续播）。
                self._on_device_lost()

    @staticmethod
    def _is_device_lost_text(message: str) -> bool:
        """错误文本是否表示「输出设备消失」。

        为什么靠文本判定：引擎把 ``DeviceLostError`` 的文案原样放进 EVENT_ERROR，
        桥接层只转发字符串（ui 层不 import player 的异常类）。这里匹配的是
        ``map_portaudio_error`` / ``engine.poll`` 里那几句**固定措辞**，
        改那几句时必须同步改这里。
        """
        text = str(message or "")
        return any(
            token in text
            for token in ("输出设备已断开", "设备已断开", "可能被拔出", "已被拔出")
        )

    def _on_player_signal(self, _payload) -> None:
        """信号路径快照变化 → 刷新面板。

        参数不用（``_payload``）：快照的权威来源是 ``bridge.poll_now()``，而不是信号携带的那份 —— 后者可能与此时此刻的引擎状态差一拍。统一走 ``_refresh_signal_panel`` 这一个入口，避免两条路径产生分歧。
        """
        self._refresh_signal_panel()

    def _on_player_queue(self, _length: int) -> None:
        """队列长度变化 → 同步播放行标记与上/下一首的可用性。

        参数 ``_length`` 不用：``_refresh_queue_panel`` 直接读模型里的曲目数，比信任信号带的长度更可靠（队列并入主表格后，「队列长度」与「表格行数」本来就是同一件事）。
        """
        self._refresh_queue_panel()

    def _on_player_busy(self, busy: bool) -> None:
        """引擎忙碌状态变化 → 灰置播放相关控件（主条 + 迷你条）。

        ``not bool(busy)``：忙碌时禁用。这是**唯一**在批处理期间禁止播放的闸门 —— 解码与写标签同时抢磁盘会让两边都变慢，而写标签中途被打断更危险。

        两个条都要同步：用户可能在迷你条上点播放，那里也必须灰掉。
        """
        self.player_bar.set_playback_enabled(not bool(busy))
        if getattr(self, "mini_player", None) is not None:
            self.mini_player.set_playback_enabled(not bool(busy))

    def _on_player_gap(self, gap_ms: float) -> None:
        """切歌/续播间隙（T05 会在这里做缝隙回填提示，本期只记 DEBUG）。"""
        log.debug("播放间隙 %.1f ms", float(gap_ms or 0.0))

    # ------------------------------------------------------------ 设备热插拔 / ASIO（v1.8.1）

    def _active_backend(self) -> str:
        """当前输出后端键（空串表示不指定）。"""
        return str(getattr(self.settings, "playback_output_backend", "") or "")

    def _setup_device_watch(self) -> None:
        """起一个 3 s 的设备表轮询（PRD P0-1，设计 §1.3）。

        三条责任边界：

        * 轮询只负责「面板/信号路径/状态栏与设备表一致」，**不重开流** ——
          播放中重开流就是一次可听见的断音，热插拔轮询没资格制造它；
        * 「正在播放时被拔」的 ≤2 s 响应由 ``DeviceLostError`` 兜底
          （见 ``_on_player_error``），轮询补的是「设备回来了」这一半；
        * 比对键是**设备名集合**，不是 PortAudio 索引（启用 ASIO 后索引整体后移，
          按索引比会每次都判定"全变了"）。
        """
        # 局部导入：player 层的类型只在这一处用得到。模块级 import 会把
        # main_window 的依赖图一路扩到整个 player 包（架构 2.3 单向依赖）。
        from ..player.constants import DEVICE_WATCH_MS
        from ..player.devices import DeviceWatcher

        if not isinstance(getattr(self, "_device_lost_notified", None), set):
            self._device_lost_notified = set()
        self._device_watcher = DeviceWatcher(
            self._active_backend(), enumerator=self.player_bridge.device_watch
        )
        timer = QTimer(self)
        timer.setInterval(int(DEVICE_WATCH_MS))
        timer.setTimerType(Qt.CoarseTimer)
        timer.timeout.connect(self._poll_device_change)
        self._device_watch_timer = timer
        timer.start()

    def _poll_device_change(self) -> None:
        """定时器槽：设备表有变化时原地刷新下拉/信号路径/状态栏。

        选中设备消失时下拉自然落到第 0 项「系统默认设备」，但
        ``settings.playback_device`` **保留旧值**（PRD P0-1 ③）：用户把 USB 解码器
        插回来就能接着用，不必重新选一遍；真正开流时 ``resolve_device`` 会把
        找不到的名字退回默认设备，不会失败。
        """
        watcher = getattr(self, "_device_watcher", None)
        bridge = getattr(self, "player_bridge", None)
        if watcher is None or bridge is None:
            return
        try:
            change = watcher.poll_once()
        except Exception:  # noqa: BLE001 - 定时器槽抛异常会打断整个轮询
            log.exception("设备表轮询失败")
            return
        if not change.changed:
            return
        # 设备回来了：允许它下次被拔出时重新提示一次（去重只压「同一次拔出」）
        for name in change.added:
            self._device_lost_notified.discard(name)
        backend = self._active_backend()
        self.settings_panel.set_output_devices(
            bridge.list_output_devices(backend), scoped=True
        )
        self._asio_present(refresh=True)
        # 设备表刚变过：原因文案必须重探，否则 tooltip 会停在旧结论上
        # （例如用户刚拔掉 ASIO 声卡，界面还写着"可用"）。
        _asio_reason_text(refresh=True)
        self._refresh_asio_state()
        # 引擎侧按新的设备表重算信号路径，再让面板立刻取新快照
        bridge.refresh_signal()
        self._refresh_signal_panel()
        self._refresh_dop_state()
        self._refresh_device_status()
        self._append_log(
            "INFO",
            f"设备表已变化：新增 {len(change.added)} 台 / 移除 {len(change.removed)} 台"
            + ("（系统默认设备已切换）" if change.default_changed else ""),
        )

    def _on_device_lost(self, device_name: str = "") -> None:
        """拔出正在播放的设备：提示一次 → 回落系统默认（PRD P0-1 ②）。

        刻意**不**自动续播：用户的耳机被拔了，程序擅自换到扬声器继续放歌，
        在办公室或客厅都是事故。这里只做三件事 —— 提示去重、下拉与状态栏回落
        到系统默认设备、日志写清楚原因。

        ``settings.playback_device`` **保留旧值**（PRD P0-1 ③ / 设计 §1.1）：
        拔掉往往只是几秒钟的事（换个口、插回去）。清空它等于把用户的选择
        一起丢掉，插回来还得重新选一遍；保留则驱动一回来「按名字定位」自然
        就命中了，用户什么都没做就恢复了。真正决定这一拍用哪台设备的是
        **引擎解析结果**（找不到名字 → 系统默认），不是这条配置。
        """
        bridge = getattr(self, "player_bridge", None)
        name = str(device_name or getattr(self.settings, "playback_device", "") or "").strip()
        notified = getattr(self, "_device_lost_notified", None)
        if not isinstance(notified, set):
            notified = self._device_lost_notified = set()
        if name in notified:
            return
        notified.add(name)
        text = i18n.tr("dev_lost_notice")
        self.status_hint.setText(text)
        self._append_log("WARNING", text)
        if bridge is not None:
            # 三处一起改：下拉回落默认、信号路径重算、状态栏写新设备名
            self.settings_panel.set_output_devices(
                bridge.list_output_devices(self._active_backend()), scoped=True
            )
            # 「设备已断开」但枚举里还挂着它（驱动崩溃/流被接管）时，下拉的
            # findData 会把它重新选中 —— 那里显示的会是"一个已经没声的设备"。
            # 所以显式落回第 0 项；blockSignals 避免把用户没做过的修改标成"未保存"。
            combo = getattr(self.settings_panel, "device_combo", None)
            if combo is not None and str(combo.currentData() or "") == name:
                blocked = combo.blockSignals(True)
                combo.setCurrentIndex(0)
                combo.blockSignals(blocked)
            self._refresh_signal_panel()
        self._refresh_dop_state()   # 拔掉的若是 DoP 唯一出路，开关要立刻灰掉
        self._refresh_device_status()
        log.warning("设备 %s 已断开，回落系统默认输出", name or "(未指定)")

    def _refresh_dop_state(self) -> None:
        """把「这台设备现在能不能直出 DoP」推给设置面板的 DSD 开关。

        为什么必须有这个调用者（v1.8.1 收口发现的空转）
        ----------------------------------------------
        ``settings_panel`` 里的 ``dop_check`` 初始就是 ``setEnabled(False)``，而
        ``set_dop_available()`` 在接上这条线之前**没有任何生产调用者** —— 也就是
        说发出去的版本里 DSD 开关永远灰着，T04 的「可开关 + 可观察」等于没上线。

        探测在引擎侧（``dop_capability``），与起播同源、零出声；串行调用也只是
        一次 ``check_output_settings``（本机 < 5 ms），只在离散事件（启动、换后端、
        设备表变化、断开、保存设置、切歌）里问，不进任何轮询循环。

        声道数按**当前源**猜：面板渲染时没有文件头，但引擎快照里有真实声道数；
        多声道 DSD 若设备只吃立体声，真正的回退发生在起播的第 4 道闸并写明原因，
        这里只负责把「大概率能/不能」如实反映出来。
        """
        bridge = getattr(self, "player_bridge", None)
        panel = getattr(self, "settings_panel", None)
        if bridge is None or panel is None:
            return
        probe = getattr(bridge, "dop_capability", None)
        setter = getattr(panel, "set_dop_available", None)
        if not callable(probe) or not callable(setter):
            return
        channels = self._current_source_channels()
        if bool(getattr(self.settings, "playback_downmix_stereo", False)):
            channels = 2
        available, reason = probe(channels or 2)
        setter(bool(available), str(reason or ""))

    def _current_source_channels(self) -> int:
        """当前源的声道数（问 DoP 能力用）；取不到返回 0。

        ``last_snapshot()`` 是桥接层缓存的上一次轮询结果（< 100 ms），问一个
        能力提示够用，不必为了它再 ``poll_now()`` 一次；桥接替身没有这个方法时
        再退回 ``poll_now()``，最后才落到 0（由调用方按立体声处理）。
        """
        bridge = getattr(self, "player_bridge", None)
        for name in ("last_snapshot", "poll_now"):
            reader = getattr(bridge, name, None)
            if not callable(reader):
                continue
            try:
                value = int((reader() or {}).get("channels") or 0)
            except Exception:  # noqa: BLE001 - 读不到就试下一个来源
                value = 0
            if value > 0:
                return value
        return 0

    def _refresh_device_status(self) -> None:
        """状态栏常驻一行「当前输出设备」，与下拉/信号路径保持同一份事实。

        取的是**下拉当前项**而不是 ``settings.playback_device``：设备被拔掉时
        下拉会回落到「系统默认设备」，但 settings 里保留着旧名字（插回来就不用
        重选）。状态栏如果说"输出设备：USB DAC"而下拉显示"系统默认设备"，
        用户看到的就是两处互相矛盾 —— 所以这里跟下拉走，配置值放进 tooltip。
        """
        label = getattr(self, "device_label", None)
        if label is None:
            return
        combo = getattr(getattr(self, "settings_panel", None), "device_combo", None)
        effective = str(combo.currentData() or "").strip() if combo is not None else ""
        configured = str(getattr(self.settings, "playback_device", "") or "").strip()
        text = effective or i18n.tr_text("系统默认设备")
        label.setText(f"{i18n.tr('dev_device')}：{text}")
        label.setToolTip(configured or text)

    def _refresh_asio_state(self) -> None:
        """把「ASIO 能不能用」推给设置面板，并在首次可用时提示一次。

        PRD 已拍板：**首次检测到 ASIO 不自动切换后端** —— 用户可能正用 MME 听着歌，
        程序擅自换后端就是一次断音。所以这里只置灰/点亮下拉项 + 提示一次
        （``playback_asio_note_seen`` 去重），切换权留给用户。
        """
        bridge = getattr(self, "player_bridge", None)
        panel = getattr(self, "settings_panel", None)
        if bridge is None or panel is None:
            return
        present = self._asio_present()
        setter = getattr(panel, "set_asio_state", None)
        if callable(setter):
            try:
                setter(present, _asio_reason_text())
            except TypeError:  # 替身面板只认一个参数（测试用），退回旧签名
                setter(present)
        if not present or bool(getattr(self.settings, "playback_asio_note_seen", False)):
            return
        # 自动化/离屏环境不写「已提示」标记：否则跑一次测试就把真人的首次提示偷走
        if os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen":
            return
        drivers = bridge.list_output_devices("asio")
        driver = str((drivers[0] or {}).get("name", "")) if drivers else ""
        self.settings.playback_asio_note_seen = True
        self._save_settings_quietly()
        text = i18n.tr("dev_asio_detected", driver=driver or "ASIO")
        self._append_log("INFO", text)
        self.status_hint.setText(text)

    def _asio_present(self, refresh: bool = False) -> bool:
        """桥接层的 ASIO 可用性查询（桥没有该方法时按"不可用"处理）。

        写这么松是因为若干个 UI 用例用的是最小替身 bridge（只有
        ``list_output_devices``）：一个能力查询不该让整条刷新链路抛异常。
        """
        probe = getattr(getattr(self, "player_bridge", None), "asio_present", None)
        if not callable(probe):
            return False
        try:
            return bool(probe(refresh=refresh))
        except Exception:  # noqa: BLE001 - 查询失败只影响下拉项，不影响播放
            log.debug("查询 ASIO 可用性失败", exc_info=True)
            return False

    # ------------------------------------------------------------ 托盘 / 迷你条

    def _attach_player_extras(self) -> None:
        """扩展钩子：建迷你条与托盘，**共享同一个 PlayerBridge**（不新建引擎）。

        三种隐藏路径（最小化 / 收缩托盘 / 切迷你条）都只调 ``hide()``，
        hideEvent 已明确不再停轮询 —— 播放与自动续播全程不受界面形态影响。
        """
        self._main_geometry = None
        self._quitting = False

        # ---- 迷你播放条 ----
        # 必须是顶层窗口：Qt 子控件随父窗口一起隐藏，若 parent=self，主窗口一
        # hide() 迷你条就永远显示不出来（主界面 ↔ 迷你条互斥可见会失效）。
        self.mini_player = MiniPlayerWindow(self.settings, self.player_lyrics, None)
        mini = self.mini_player
        mini.playRequested.connect(self.player_toggle)
        mini.pauseRequested.connect(self.player_toggle)
        mini.stopRequested.connect(self._on_player_stop)
        mini.nextRequested.connect(self.player_next)
        mini.prevRequested.connect(self.player_prev)
        mini.seekRequested.connect(self.player_bridge.seek)
        mini.volumeChanged.connect(self._on_volume_dragged)
        mini.modeChanged.connect(self._on_mode_changed)
        mini.viewModeToggled.connect(self.switch_to_main_window)
        # 关闭键复用主窗口的 closeEvent：tray/quit 分流、未保存参数确认只有一份实现
        mini.closeRequested.connect(self.close)
        mini.playlistRequested.connect(self.open_playlists)
        self.player_bar.viewModeToggled.connect(self.switch_to_mini_window)

        # 迷你条初值：与当前主条完全一致（引擎事件之后会自动同步）
        mini.set_state(self.player_bar.current_state())
        mini.set_volume(self.player_bar.volume_db())
        mini.set_volume_mode(
            str(getattr(self.settings, "playback_volume_mode", "bypass") or "bypass")
        )
        mini.set_mode(self.player_bar.current_mode())
        mini.set_playback_enabled(
            not bool(getattr(self.player_bridge.engine, "busy", False))
        )
        snapshot = self.player_bridge.last_snapshot() or self.player_bridge.snapshot()
        mini.set_track(snapshot.get("track"))
        mini.set_position(
            int(snapshot.get("position_ms") or 0), int(snapshot.get("duration_ms") or 0)
        )
        self.mini_player.hide()

        # ---- 托盘 ----
        self.tray_icon = QSystemTrayIcon(self._tray_icon(), self)
        self.tray_icon.setToolTip(i18n.tr("ui_mini_title"))
        tray_menu = QMenu()
        self.tray_show_action = tray_menu.addAction(
            i18n.tr("ui_tray_show"), self.restore_from_tray
        )
        self.tray_play_action = tray_menu.addAction(
            i18n.tr("ui_tray_playpause"), self.player_toggle
        )
        tray_menu.addSeparator()
        self.tray_quit_action = tray_menu.addAction(
            i18n.tr("ui_tray_quit"), self.quit_from_tray
        )
        self.tray_icon.setContextMenu(tray_menu)
        self.tray_icon.activated.connect(self._on_tray_activated)
        # 建完即显示：用户预期是「托盘图标常驻右下角」。原来只有「关闭到托盘」
        # 那一刻才 show，而切迷你条 / 回主界面 / 从托盘恢复三处又各自 hide 了
        # 一次 —— 结果是一回主界面图标就消失，等于没有托盘入口。
        # 系统托盘不可用时（少数 Linux 桌面 / 无 shell 环境）静默跳过。
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray_icon.show()

    @staticmethod
    def _tray_icon() -> QIcon:
        """托盘图标：优先 PNG（透明底），退回 ICO；都没有给空图标不崩。"""
        try:
            from ..core.paths import asset_path

            path = asset_path("app.png") or asset_path("app.ico")
            if path is not None:
                return QIcon(str(path))
        except OSError:
            pass
        return QIcon()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        """单击 / 双击托盘图标恢复主窗口（右键交给菜单）。"""
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.restore_from_tray()

    def switch_to_mini_window(self) -> None:
        """主界面 → 迷你条：记住位置、隐藏主窗口、轮询继续跑。

        托盘图标在这里**不隐藏**：它要常驻右下角。用户从主界面切到迷你条后
        仍然希望托盘里有这个程序的图标（那是唯一的"回主界面"入口之一）。
        """
        if getattr(self, "mini_player", None) is None:
            return
        self._main_geometry = self.saveGeometry()
        self.hide()
        self.mini_player.show()
        self.mini_player.raise_()
        self.mini_player.update_lyrics()
        self.settings.playback_mini_bar = True
        log.debug("已切到迷你播放条（轮询保持运行）")

    def switch_to_main_window(self) -> None:
        """迷你条 → 主界面：两边互斥可见，状态/歌词由同一个桥同步。

        托盘图标**不隐藏**（常驻）：回到主界面正是最容易被误以为"可以把这个
        图标关掉了"的时刻，而它其实是常驻入口。
        """
        if getattr(self, "mini_player", None) is None:
            return
        self.mini_player.hide()
        self.settings.playback_mini_bar = False
        if self._main_geometry is not None:
            self.restoreGeometry(self._main_geometry)
        self.show()
        self.raise_()
        self.activateWindow()

    def restore_from_tray(self) -> None:
        """托盘「显示主窗口」：先隐藏迷你条，再恢复主窗口。

        托盘图标**不隐藏**：图标本来就是点它才触发本函数的，收起它等于
        "点了图标，图标没了"。
        """
        if getattr(self, "mini_player", None) is not None:
            self.mini_player.hide()
        self.settings.playback_mini_bar = False
        if self._main_geometry is not None:
            self.restoreGeometry(self._main_geometry)
        self.show()
        self.raise_()
        self.activateWindow()
        self.status_hint.setText(i18n.tr("ui_restored_from_tray"))

    def quit_from_tray(self) -> None:
        """托盘「退出」：复用主窗口的完整清理路径。"""
        if self._quitting:
            return
        self._finish_quit()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _hide_to_tray(self) -> None:
        """关闭按钮 → 托盘：只隐藏窗口，不保存会话/不关引擎/不停轮询。"""
        if getattr(self, "mini_player", None) is not None:
            self.mini_player.hide()
        self.settings.playback_mini_bar = False
        self.hide()
        if (
            self.tray_icon is not None
            and QSystemTrayIcon.isSystemTrayAvailable()
        ):
            self.tray_icon.show()
        log.info("主窗口已收缩到托盘，播放继续")

    def _apply_playback_i18n(self) -> None:
        """语言切换后刷新播放区的**动态**文案（静态文案由 localize_tree 负责）。"""
        self.player_bar.set_state(self.player_bar.current_state())
        self.player_bar.set_mode(self.player_bar.current_mode())
        self.player_bar.set_volume(self.player_bar.volume_db())
        self.player_lyrics._refresh_offset_label()
        self.player_eq.refresh_texts()
        self.player_signals.refresh_texts()
        if getattr(self, "mini_player", None) is not None:
            self.mini_player.refresh_texts()
        self.right_tabs.setTabText(1, i18n.tr_text("参数"))
        if getattr(self, "mini_player", None) is not None:
            self.mini_player.refresh_texts()
        if getattr(self, "tray_icon", None) is not None:
            self.tray_show_action.setText(i18n.tr("ui_tray_show"))
            self.tray_play_action.setText(i18n.tr("ui_tray_playpause"))
            self.tray_quit_action.setText(i18n.tr("ui_tray_quit"))
            self.tray_icon.setToolTip(i18n.tr("ui_mini_title"))

    # ---- 播放命令 ----

    def _player_ready(self) -> bool:
        """播放功能是否可用（总开关 + 桥是否在）。"""
        return self.player_bridge is not None and bool(
            getattr(self.settings, "playback_enabled", True)
        )

    def player_toggle(self) -> None:
        """播放/暂停（空格与播放条共用）。

        v1.6.1 用户反馈的语义：列表为空 → 提示并拒绝；有选中 → 从选中起播；
        无选中 → 从第一首起播；暂停中 → 恢复。
        """
        if not self._player_ready():
            self._append_log("WARNING", i18n.tr("play_disabled"))
            return
        tracks = self.model.tracks()
        if not tracks:
            self._append_log("WARNING", i18n.tr("列表没有歌曲，无法播放"))
            self.status_hint.setText(i18n.tr_text("列表没有歌曲，无法播放"))
            return
        from ..player.constants import PlayerState

        state = self.player_bridge.engine.state
        if state is PlayerState.PAUSED:
            self.player_bridge.play_current()
            return
        if state is PlayerState.PLAYING or state is PlayerState.LOADING:
            self.player_bridge.pause()
            return
        selected = self._selected_tracks()
        target = selected[0] if selected else tracks[0]
        self._play_track(target)

    def _on_player_stop(self) -> None:
        """停止按钮：立刻停播并清除播放状态（用户反馈 4）。"""
        self._force_stop_player()

    def _force_stop_player(self) -> None:
        """清空/移除/删除列表联动：立刻停播 + 清除播放标记。

        不停的话旧曲会一直放下去，还会跟下一次起播叠在一起 —— 引擎侧已修
        「直连起播不拆旧会话」的根因，这里把 UI 的状态也一并清干净。
        """
        try:
            from ..player.constants import PlayerState

            if self.player_bridge.engine.state is not PlayerState.IDLE:
                self.player_bridge.stop()
        except Exception:  # noqa: BLE001
            log.debug("强制停止失败", exc_info=True)
        self.player_bar.set_state("IDLE")
        self.model.set_playing(None)

    def player_next(self) -> None:
        """下一首（快捷键 / 菜单 / 播放条三处共用）。

        ``_player_ready()`` 先判：播放功能可能被设置关闭（如纯标签编辑场景），此时按键不该有任何反应，也不该报错。
        """
        if self._player_ready():
            self.player_bridge.next()

    def player_prev(self) -> None:
        """上一首。为什么用 ``prev`` 而不是 ``previous``：引擎与 T04 的接口都写作 ``prev``，这里保持一致，两个名字在 ``PlayQueue`` 里是同义别名。"""
        if self._player_ready():
            self.player_bridge.prev()

    def player_volume_step(self, delta_db: float) -> None:
        """音量微调（Ctrl+↑ / Ctrl+↓，步长 1 dB）。"""
        current = float(getattr(self.settings, "playback_volume_db", 0.0) or 0.0)
        target = max(-60.0, min(0.0, current + float(delta_db)))
        self.settings.playback_volume_db = target
        self.player_bar.set_volume(target)
        value = self.player_bridge.set_volume(target)
        self.status_hint.setText(
            i18n.tr_format("音量 {value}", value=f"{value:+.1f} dB")
        )

    def player_mute(self) -> None:
        """静音/取消静音：在 0 dB 与 -60 dB 之间切换。"""
        current = float(getattr(self.settings, "playback_volume_db", 0.0) or 0.0)
        target = 0.0 if current <= -59.9 else -60.0
        self.settings.playback_volume_db = target
        self.player_bar.set_volume(target)
        self.player_bridge.set_volume(target)
        self._append_log(
            "INFO",
            i18n.tr_text("已静音" if target <= -59.9 else "已取消静音"),
        )

    def play_current_row(self) -> None:
        """双击表格行 → 起播该行（CUE 子轨自动带 ``start_ms``）。"""
        rows = self._selected_rows()
        if not rows:
            index = self.table.currentIndex()
            if not index.isValid():
                return
            rows = [self.proxy.mapToSource(index).row()]
        track = self.model.track_at(rows[0])
        if track is None:
            return
        self._play_track(track)

    def _play_track(self, track: Track) -> bool:
        """起播一首（从主表格双击/右键来）。"""
        if not self._player_ready():
            self._append_log("WARNING", i18n.tr("播放功能已关闭"))
            return False
        if bool(getattr(self.player_bridge.engine, "busy", False)):
            self._append_log("WARNING", "批处理进行中，暂不能开始播放")
            return False
        # CUE 子轨的 start_ms 由 QueueItem.from_track 从 cue_track_entry 取，
        # 这里显式传一次偏移，保证「整轨文件 + 子轨起点」不会从 0 开始
        start_ms = 0
        entry = track.cue_track_entry
        if entry is not None:
            start_ms = max(0, int(getattr(entry, "start_ms", 0) or 0))
        # 队列并入列表（v1.6.1 用户反馈）：双击哪行，整个主列表就是播放队列、
        # 从该行开始按顺序播 —— 播放器的常规语义，右键「下一首播放」仍可插播。
        ok = False
        if self.model.rowCount() > 0:
            self.player_bridge.enqueue(list(self.model.tracks()), replace=True)
            row = self._row_of_track(track)
            if 0 <= row < self.model.rowCount():
                ok = self.player_bridge.play_index(row)
        if not ok:
            ok = self.player_bridge.play_track(track, start_ms=start_ms)
        if ok:
            self._append_log(
                "INFO",
                i18n.tr_format("起播：{name}", name=track.path.name),
            )
        return ok

    def add_selected_to_queue(self, *, play_next: bool = False) -> None:
        """右键「加入队列 / 下一首播放」。"""
        tracks = self._selected_tracks()
        if not tracks:
            return
        if play_next and len(tracks) == 1:
            self.player_bridge.play_next(tracks[0])
        else:
            self.player_bridge.enqueue(tracks)
        self._refresh_queue_panel()
        self._append_log(
            "INFO",
            i18n.tr_format(
                "{count} 首已{action}",
                count=len(tracks),
                action=i18n.tr_text("插到下一首" if play_next else "加入队列"),
            ),
        )

    def replace_queue_with_tracks(self) -> None:
        """用主列表当前内容整队替换（不改磁盘、不影响已编辑标签）。"""
        tracks = self.model.tracks()
        if not tracks:
            self._append_log("WARNING", i18n.tr("列表为空，无可加入队列的曲目"))
            return
        self.player_bridge.enqueue(tracks, replace=True)
        self._refresh_queue_panel()
        self._append_log(
            "INFO",
            i18n.tr_format("队列已替换为当前列表：{count} 首", count=len(tracks)),
        )

    # ---- 播放条 / 面板回调 ----

    def _on_volume_dragged(self, db: float) -> None:
        """用户拖动音量滑杆 → 立即生效（并自动解开「旁路」）。

        **旁路是默认值，不是功能锁**：设置里 ``playback_volume_mode`` 默认 ``bypass``（0 dB 直通，位完美取向）。用户一旦拖到非 0 dB，说明他明确要求软件音量生效 —— 此时自动切到 ``software``，否则「拖了没反应」比不给拖更糟。

        切模式后要把新值回写给主条与迷你条（``set_volume_mode``），否则下次打开设置面板会看到下拉框还是「旁路」。

        末尾 ``_refresh_signal_panel()``：音量模式是信号链上的一级，旁路/软件增益的画法不同，必须立即重绘。
        """
        self.settings.playback_volume_db = float(db)
        # 旁路是「默认值」，不是「功能锁」：用户拖音量 = 明确要求软件音量生效。
        # 引擎 set_volume 直接读 settings.playback_volume_mode，改完立即生效。
        if float(db) != 0.0 and getattr(self.settings, "playback_volume_mode", "bypass") != "software":
            self.settings.playback_volume_mode = "software"
            self.player_bar.set_volume_mode("software")
            if getattr(self, "mini_player", None) is not None:
                self.mini_player.set_volume_mode("software")
        self.player_bridge.set_volume(float(db))
        if getattr(self, "mini_player", None) is not None:
            self.mini_player.set_volume(float(db))
        self._refresh_signal_panel()

    def _on_volume_reset(self) -> None:
        """双击归零：回到 0 dB 旁路（位完美取向）。"""
        self.settings.playback_volume_db = 0.0
        if getattr(self.settings, "playback_volume_mode", "bypass") != "bypass":
            self.settings.playback_volume_mode = "bypass"
            self.player_bar.set_volume_mode("bypass")
        self.player_bar.set_volume(0.0)
        self.player_bridge.set_volume(0.0)
        self._refresh_signal_panel()

    def _on_mode_changed(self, mode: str) -> None:
        """播放模式变化 → 存设置、下发给引擎、同步两个条与状态栏。

        ``applied = self.player_bridge.set_mode(mode)`` 用**返回值**回写界面，而不是用传进去的 ``mode``：引擎可能因当前队列为空/只有一首而把 ``shuffle`` 降级成 ``sequential``。界面必须显示实际生效的那个，否则会出现「显示随机但播的顺序」。

        ``i18n.tr(f"pl_mode_{applied}")`` 动态拼键：四种模式的键名是规则生成的，手写四个分支只会更容易漏。
        """
        self.settings.playback_mode = str(mode)
        applied = self.player_bridge.set_mode(mode)
        self.player_bar.set_mode(applied)
        if getattr(self, "mini_player", None) is not None:
            self.mini_player.set_mode(applied)
        self.status_hint.setText(
            i18n.tr(f"pl_mode_{str(applied)}")
        )
        self._refresh_queue_panel()
        self._refresh_signal_panel()

    def _set_mode_from_menu(self, key: str) -> None:
        """菜单里选播放模式：同步按钮、设置与引擎。"""
        self.player_bar.set_mode(key)
        self._on_mode_changed(key)
        if getattr(self, "_mode_menu", None) is not None:
            for action in self._mode_menu.actions():
                data = action.text()
                action.setChecked(data == i18n.tr(f"pl_mode_{key}"))

    def _on_bar_collapsed(self, collapsed: bool) -> None:
        # 折叠状态存 Settings（会话内生效；Settings 暂无专属字段，见 T04 回报）
        """播放条折叠状态变化。

        ``setattr(self.settings, "playback_bar_collapsed", ...)`` 而不是直接赋值：``Settings`` 目前**没有**这个专属字段（T04 已回报），用 ``setattr`` 会动态挂一个属性。这样做的好处是「会话内生效」且不会因为字段缺失而 ``AttributeError``；代价是它不会被 ``save()`` 持久化 —— 所以下一行同时把 ``playback_bar_visible`` 置真（那个字段是存在的）。
        """
        setattr(self.settings, "playback_bar_collapsed", bool(collapsed))
        self.settings.playback_bar_visible = True

    def set_signal_panel_visible(self, visible: bool) -> None:
        """展开/收起信号路径面板（播放条开关与菜单共用）。"""
        self.player_signals.setVisible(bool(visible))
        self.settings.playback_signal_panel_visible = bool(visible)
        self.player_bar.set_signal_panel_visible(bool(visible))
        if visible:
            # 走单一入口（poll_now → update_from），不用 ≤100 ms 陈旧的 last_snapshot
            self._refresh_signal_panel()

    def toggle_signal_panel(self) -> None:
        """切换信号路径面板显隐（``set_signal_panel_visible`` 的反向包装）。

        单独留一个无参方法是因为菜单动作与快捷键都要求「无参回调」；而显隐逻辑必须只有一处，所以这里只算新状态，动作全交给上面那个方法。
        """
        self.set_signal_panel_visible(not self.player_signals.isVisible())

    def _on_eq_gains(self, gains) -> None:
        """EQ 各段增益变化 → 存设置、下发引擎、刷信号路径。

        ``[float(value) for value in (gains or [])]`` 强制转浮点：面板可能传出 numpy 的标量类型（``np.float32``），直接存进 ``Settings`` 会让它无法 JSON 序列化，到 ``save()`` 时才炸 —— 那时已经离现场很远了。

        EQ 增益不判断是否旁路就直接下发：引擎侧自己会在旁路/DoP/严格独占时忽略它。UI 层不该重复实现那套规则（重复实现必然分叉）。
        """
        values = [float(value) for value in (gains or [])]
        self.settings.playback_eq_gains = values
        self.player_bridge.set_eq_gains(values)
        self._refresh_signal_panel()

    def _on_eq_enabled(self, enabled: bool) -> None:
        """EQ 开关变化，并在打开时**顺带解开全局 DSP 直通**。

        ``playback_dsp_bypass`` 为真时整条 DSP 链被旁路，此时打开 EQ 是「开了没效果」—— 注释里那句「比不给开更糟」是关键：
        用户会以为 EQ 坏了、或者以为自己的耳机没问题，而真相只是一个没人告诉他的全局开关。
        所以这里自动解旁路并记一条 INFO 日志（让用户知道发生了什么）。

        关闭 EQ 时**不**自动恢复旁路：用户可能是为了对比效果而临时关掉，自动改回去会让 A/B 对比失效。
        """
        enabled = bool(enabled)
        self.settings.playback_eq_enabled = enabled
        self.player_bridge.set_eq_enabled(enabled)
        if enabled and bool(getattr(self.settings, "playback_dsp_bypass", True)):
            # 打开 EQ 就必须解开全局直通，否则「开了没效果」比不给开更糟
            self.settings.playback_dsp_bypass = False
            self.player_bridge.set_bypass(False)
            self._append_log("INFO", "启用均衡器：已关闭全局 DSP 直通")
        self._refresh_signal_panel()
        self._append_log(
            "INFO",
            i18n.tr_text("均衡器已启用" if enabled else "均衡器已旁路"),
        )

    def _on_eq_preset_saved(self, name: str, gains) -> None:
        """用户保存了自定义 EQ 预设：写进 Settings 并落盘（重启后仍在）。"""
        key = str(name or "").strip()
        if not key:
            return
        presets = dict(getattr(self.settings, "playback_eq_custom_presets", {}) or {})
        presets[key] = [float(value) for value in (gains or [])]
        self.settings.playback_eq_custom_presets = presets
        self._save_settings_quietly()
        self._append_log("INFO", f"已保存自定义 EQ 预设：{key}")

    def _on_eq_preset_deleted(self, name: str) -> None:
        """用户删除了自定义 EQ 预设：同步设置并落盘。"""
        key = str(name or "").strip()
        if not key:
            return
        presets = dict(getattr(self.settings, "playback_eq_custom_presets", {}) or {})
        if presets.pop(key, None) is None:
            return
        self.settings.playback_eq_custom_presets = presets
        self._save_settings_quietly()
        self._append_log("INFO", f"已删除自定义 EQ 预设：{key}")

    def _save_settings_quietly(self) -> None:
        """保存设置；磁盘不可写时只记日志，绝不弹窗打断播放。"""
        try:
            self.settings.save()
        except OSError as exc:
            self._append_log("WARNING", f"设置保存失败：{exc}")

    def show_eq_panel(self) -> None:
        """EQ 面板（非模态）：独立窗口，不占主布局空间。"""
        if self.eq_dialog is None:
            dialog = QDialog(self)
            dialog.setObjectName("eqDialog")
            dialog.setWindowTitle(i18n.tr_text("均衡器 · 20 段"))
            dialog.resize(1000, 560)
            dialog.setMinimumSize(880, 500)
            layout = QVBoxLayout(dialog)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(self.player_eq)
            self.eq_dialog = dialog
            self._center_dialog(dialog, 1000, 560)
        self.eq_dialog.show()
        self.eq_dialog.raise_()
        self.eq_dialog.activateWindow()

    def _center_dialog(self, dialog: QDialog, width: int, height: int) -> None:
        """把对话框居中到主窗口（并夹到屏幕可用区域内，避免多屏时跑出视野）。"""
        if dialog.width() != width or dialog.height() != height:
            dialog.resize(width, height)
        try:
            frame = self.frameGeometry()
            left = frame.x() + (frame.width() - width) // 2
            top = frame.y() + (frame.height() - height) // 2
            screen = self.screen() or QApplication.primaryScreen()
            if screen is not None:
                area = screen.availableGeometry()
                left = max(area.left(), min(left, area.right() - width))
                top = max(area.top(), min(top, area.bottom() - height))
            dialog.move(left, top)
        except Exception:  # noqa: BLE001 - 定位失败不该影响面板打开
            pass

    # ------------------------------------------------------------ 界面不透明度

    def _stored_ui_opacity(self) -> int:
        """读设置里的整窗不透明度（缺字段/坏值回落 95，``0`` 原样返回交给夹紧）。"""
        raw = getattr(self.settings, "ui_opacity", UI_OPACITY_DEFAULT)
        if raw is None:
            return UI_OPACITY_DEFAULT
        try:
            return int(raw)
        except (TypeError, ValueError):
            return UI_OPACITY_DEFAULT

    def _apply_ui_opacity(self, value: int, *, persist: bool = False) -> None:
        """整窗不透明度（10–100%）：立即生效，``persist`` 时写盘。

        只对主窗口用 ``setWindowOpacity``：子面板（迷你条）有自己的透明度设置，
        两者互不影响。个别平台（无合成器）不支持整窗透明度，此时静默跳过。
        """
        try:
            percent = int(value)
        except (TypeError, ValueError):
            percent = UI_OPACITY_DEFAULT
        percent = max(UI_OPACITY_MIN, min(UI_OPACITY_MAX, percent))
        try:
            self.setWindowOpacity(percent / 100.0)
        except Exception:  # noqa: BLE001 - 平台不支持时不能让主界面崩
            pass
        if persist:
            self.settings.ui_opacity = percent
            try:
                self.settings.save()
            except OSError:
                pass

    def _on_ui_opacity(self, value: int) -> None:
        """滑杆拖动中：只改窗口，不写盘（避免每一步都存一次文件）。"""
        self._apply_ui_opacity(value, persist=False)

    def _persist_ui_opacity(self, value: int) -> None:
        """滑杆松手：落盘 ``ui_opacity``，重启后保持。"""
        self._apply_ui_opacity(value, persist=True)

    def toggle_eq_panel(self) -> None:
        """切换 EQ 面板显隐（面板是独立非模态窗口）。

        先判 ``isVisible()`` 再决定 hide 还是 show：``eq_dialog`` 一旦创建就不会销毁（复用同一个实例），所以「已存在但隐藏」和「还没创建」是两种不同状态，不能只判 ``is None``。
        """
        if self.eq_dialog is not None and self.eq_dialog.isVisible():
            self.eq_dialog.hide()
            return
        self.show_eq_panel()

    # ---- 队列面板 ----

    def _refresh_queue_panel(self) -> None:
        """队列并入主表格后：同步播放行标记 + 按列表内容灰置上/下一首。"""
        self._sync_playing_row(None)
        has_tracks = bool(self.model.tracks())
        self.player_bar.set_nav_enabled(has_tracks)
        if getattr(self, "mini_player", None) is not None:
            self.mini_player.set_nav_enabled(has_tracks)

    def _sync_playing_row(self, data) -> None:
        """把正在播放的曲目映射到主表格行：加粗标记 + 自动滚动定位。"""
        try:
            track = None
            if isinstance(data, dict):
                track = self._track_by_payload(data)
            elif data is None:
                snap = self.player_bridge.last_snapshot() or {}
                cur = snap.get("track")
                if isinstance(cur, dict):
                    track = self._track_by_payload(cur)
            before = self.model.playing_row()
            self.model.set_playing(track)
            after = self.model.playing_row()
            # 只在「播放的曲目真的换了」时滚动：progress 刷新等重复调用不会
            # 反复抢走用户正在浏览的视图位置
            if after >= 0 and after != before:
                self._scroll_to_row(after)
        except Exception:  # noqa: BLE001 - 标记失败不影响播放
            log.debug("播放行同步失败", exc_info=True)

    def _scroll_to_row(self, row: int, select: bool = False) -> bool:
        """按源模型行号把表格滚到该行（经 proxy 映射，兼容筛选与排序）。

        返回 ``True`` 表示该行当前可见并已定位；``False`` 表示被筛选条件隐藏。
        """
        if row < 0 or row >= self.model.rowCount():
            return False
        proxy_index = self.proxy.mapFromSource(self.model.index(row, 0))
        if not proxy_index.isValid():
            return False
        view = getattr(self, "table", None)
        if view is None:
            return False
        view.scrollTo(proxy_index, QAbstractItemView.PositionAtCenter)
        if select:
            view.selectionModel().select(
                proxy_index,
                QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows,
            )
            view.setCurrentIndex(proxy_index)
        return True

    def _locate_playing(self) -> None:
        """用户主动要求「定位到正在播放」：必要时先放宽筛选再定位并选中。"""
        row = self.model.playing_row()
        if row < 0:
            self.status_hint.setText(i18n.tr_text("当前没有正在播放的歌曲"))
            return
        if not self._scroll_to_row(row, select=True):
            # 被搜索/筛选挡住：清掉筛选，再定位一次（只在用户主动触发时这么做）
            self.search_edit.clear()
            self.proxy.set_text("")
            if hasattr(self, "_select_verdict_filter"):
                self._select_verdict_filter("all")
            elif hasattr(self.proxy, "set_verdict_group"):
                self.proxy.set_verdict_group("all")
            if not self._scroll_to_row(row, select=True):
                self.status_hint.setText(i18n.tr_text("当前没有正在播放的歌曲"))
                return
        self.table.setFocus(Qt.OtherFocusReason)

    def _track_by_payload(self, data: dict):
        """把引擎事件里的曲目 payload 映射回列表里的 ``Track`` 对象（找不到返回 ``None``）。

        **必须先比路径、再比 CUE 轨号**，两轮而不是一轮：
        同一个整轨 FLAC 展开成 12 首后，12 个 ``Track`` 的 ``path`` 完全相同。只比路径会返回第一条 —— 表现为「播第 5 首、表格高亮第 1 首」。

        ``cue_seq`` 的取法有两个兼容分支：

        * payload 带 ``cue_sequence`` → 用它精确比；
        * 不带 → 直接返回第一个路径匹配项。这是**非 CUE 文件**的正常路径，此时路径就是唯一标识（也就没有歧义）。

        ``getattr(entry, "sequence", getattr(entry, "index", -1))`` 双层 ``getattr``：``CueTrack`` 的序号字段历史上叫过两个名字，两种都要认。

        ``import Path as _P`` 局部导入并起别名：避免与本模块里可能存在的 ``Path`` 用法冲突，也让这段「只在这里用一次」的导入不外泄。
        """
        path = str(data.get("path") or "")
        if not path:
            return None
        from pathlib import Path as _P

        target = _P(path)
        cue_seq = -1
        for t in self.model.tracks():
            if t.path == target:
                entry = getattr(t, "cue_track_entry", None)
                seq = int(getattr(entry, "sequence", getattr(entry, "index", -1)) or -1) if entry else -1
                if data.get("cue_sequence") is not None:
                    try:
                        cue_seq = int(data.get("cue_sequence") or -1)
                    except (TypeError, ValueError):
                        cue_seq = -1
                    if seq == cue_seq:
                        return t
                else:
                    return t
        return None

    def _row_of_track(self, track: Track) -> int:
        """找 ``Track`` 在源模型里的行号（找不到 ``-1``）。

        **两轮查找**：

        1. 先按**对象身份**（``is``）比 —— 最快、最准，覆盖绝大多数情况（表格里的对象就是这个对象）；
        2. 再按「路径 + CUE 实体身份」比 —— 覆盖「对象被复制过」的情况（比如撤销栈、右键菜单取出的一份引用）。

        第二轮用 ``getattr(t, "cue_track_entry", None) is ...`` 比**对象身份**而不是比序号：``CueTrackEntry`` 在同一个 ``CueSheet`` 里是唯一实例，身份比较比取值比较更便宜也更不会错（序号字段名有历史包袱）。
        """
        for i, t in enumerate(self.model.tracks()):
            if t is track:
                return i
        for i, t in enumerate(self.model.tracks()):
            if t.path == track.path and getattr(t, "cue_track_entry", None) is getattr(
                track, "cue_track_entry", None
            ):
                return i
        return -1

    def _on_queue_activated(self, index: int) -> None:
        """在主表格里双击/回车某行 → 从该行起播（队列即列表）。

        ``play_index`` 返回 ``False`` 说明该行在队列里的对象已失效（列表被改动过但队列还没同步）。此时记一条 WARNING 让用户知道「点了但没播」的原因，而不是静默无反应。
        """
        if not self._player_ready():
            self._append_log("WARNING", i18n.tr("播放功能已关闭"))
            return
        if not self.player_bridge.play_index(int(index)):
            self._append_log("WARNING", i18n.tr("该项已不可用，已跳过"))

    def _on_queue_remove(self, index: int) -> None:
        """从队列移除一项（不删磁盘、不影响列表）。

        调用后必刷 ``_refresh_queue_panel``：移除会让后续项整体前移，当前播放行的高亮与上/下一首的可用性都得重算。
        """
        self.player_bridge.remove_index(int(index))
        self._refresh_queue_panel()

    def _on_queue_clear(self) -> None:
        """清空队列（**不**清主表格里的曲目）。

        注释与日志里都强调这点：队列清空后表格还在，用户可能以为「清空队列」会把曲目一起扔掉。日志里明确写「队列已清空」而不是「已清空」。
        """
        self.player_bridge.clear_queue()
        self._refresh_queue_panel()
        self._append_log("INFO", i18n.tr("队列已清空"))

    def _on_queue_play_next(self, index: int) -> None:
        """队列面板已并入主表格，本槽仅保留兼容签名。"""
        return None

    def _on_queue_locate(self, index: int) -> None:
        """队列面板已并入主表格，本槽仅保留兼容签名。"""
        return None

    def _cover_for(self, path) -> Optional[bytes]:
        """从主列表里找到同一路径的 Track，取它的封面字节（没有就返回 None）。"""
        if not path:
            return None
        for track in self.model.tracks():
            if str(track.path) == str(path):
                return track.working.cover or track.original.cover
        return None

    def _build_action_bar(self) -> QWidget:
        """功能区：按语义切成 8 个竖列分区，每列最多 2 个按钮。

        为什么不再横排成一两行
        ----------------------
        原来 15 个按钮挤在两行里，靠 `addStretch` 和竖线分隔，视觉上没有层级：
        「添加文件」和「清理假无损」看起来同等重要，用户每次都要重新找；
        而且德/俄/法语的长文案会把行撑开、把右侧按钮挤到下一行，布局随语言漂移。

        为什么是 8 列 × 每列 ≤2 个
        -------------------------
        列高由**按钮最多的那一列**决定，而纵向预算是硬约束：

        * 原两行横排 = 74 px，1040×720 最小窗下表格可见 3 行（既有回归基线）；
        * 每列 5 个（4 列方案）= 236 px，表格只剩 1 行 —— 完全不可用；
        * 每列 3 个（6 列方案）= 117 px，实测表格掉到 2 行，踩破基线；
        * 每列 2 个（本方案）= 81 px，表格 3 行保住，且只比原版多 7 px。

        临界点实测：功能区 > 102 px 时 1040×720 下少一行可见（见模块级
        ``MIN_ACTION_BAR_HEIGHT_OK``）；「≤2 个按钮」是唯一既能竖排分区、
        又不吃掉表格行的分法。当前实际高度 85 px，留 17 px 余量。

        左右分组
        --------
        前七列（导入/列表/歌单/处理/写入/检查/清理）都是「对曲库做事」，贴左成组；
        「视图」列（更多/侧栏）是全局辅助入口，靠带最小宽度的弹性留白顶到最右。
        这样右侧那片常被浪费的空白有了用途，两类按钮也在物理上分开。
        """
        bar = QWidget()
        outer = QHBoxLayout(bar)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(6)

        # ---- 第 1 列：导入 ----
        self.btn_add_files = self._button(i18n.tr("add_files"), self.add_files, ghost=True, i18n_key="add_files")
        self.btn_add_folder = self._button(i18n.tr("add_folder"), self.add_folder, ghost=True, i18n_key="add_folder")
        outer.addWidget(
            self._action_column(
                "action_col_import", (self.btn_add_files, self.btn_add_folder)
            )
        )

        # ---- 第 2 列：列表（对"当前列表"增删，不碰磁盘）----
        self.btn_remove = self._button(i18n.tr("remove"), self.remove_selected, ghost=True, i18n_key="remove")
        self.btn_clear = self._button(i18n.tr("clear"), self.clear_all, ghost=True, i18n_key="clear")
        self.btn_clear.setToolTip("清空当前列表（不删除磁盘文件）")
        outer.addWidget(
            self._action_column(
                "action_col_list", (self.btn_remove, self.btn_clear)
            )
        )

        # ---- 第 3 列：播放列表（独立成列：它是"长期资产"，不是一次性操作）----
        self.btn_playlist = self._button(
            i18n.tr("ui_playlist"), self.open_playlists, ghost=True, i18n_key="ui_playlist"
        )
        self.btn_playlist.setToolTip("保存 / 载入自定义播放列表；上次播放的列表会在启动时自动恢复")
        outer.addWidget(
            self._action_column("action_col_playlist", (self.btn_playlist,))
        )

        # ---- 第 4 列：处理（主流程，主按钮在此）----
        self.btn_auto = self._button(i18n.tr("auto"), self.run_auto, i18n_key="auto")
        self.btn_auto.setObjectName("primary")
        self.btn_auto.setToolTip("匹配 → 补全 → 清理水印 → 写标签 → 歌词（按当前参数）")
        self.btn_local = self._button(i18n.tr("local_only"), self.run_local_only, ghost=True, i18n_key="local_only")
        self.btn_local.setToolTip("不联网：清理水印、补全空白字段、写标签、重命名")
        outer.addWidget(
            self._action_column(
                "action_col_process", (self.btn_auto, self.btn_local)
            )
        )

        # ---- 第 5 列：写入（落盘与中止，都是"对处理结果的动作"）----
        self.btn_save_all = self._button(i18n.tr("save_all"), self.confirm_save_all, i18n_key="save_all")
        self.btn_save_all.setObjectName("success")
        self.btn_save_all.setToolTip("把列表里所有未写入的标签变更确认并保存到磁盘（会二次确认）")
        self.btn_stop = self._button(i18n.tr("stop"), self.stop, ghost=True, i18n_key="stop")
        self.btn_stop.setEnabled(False)
        outer.addWidget(
            self._action_column(
                "action_col_write", (self.btn_save_all, self.btn_stop)
            )
        )

        # ---- 第 6 列：检查（分析类，不动文件）----
        self.btn_dedup = self._button(
            i18n.tr("dedup"), self.run_dedup, ghost=True, i18n_key="dedup"
        )
        self.btn_dedup.setObjectName("primary")
        self.btn_dedup.setToolTip(i18n.tr("dedup_tip_recycle") + "（Ctrl+Shift+U）")
        self.btn_auth = self._button(i18n.tr("auth"), self.run_authenticity, ghost=True, i18n_key="auth")
        self.btn_auth.setToolTip("频谱分析判定是否真无损（需解码，速度约 0.3~1 秒/首）")
        outer.addWidget(
            self._action_column(
                "action_col_check", (self.btn_dedup, self.btn_auth)
            )
        )

        # ---- 第 7 列：清理（两个危险操作，位置固定、远离主流程）----
        self.btn_cleanup = self._button(i18n.tr("cleanup"), self.run_cleanup, ghost=True, i18n_key="cleanup")
        self.btn_cleanup.setObjectName("danger")
        self.btn_cleanup.setToolTip("把判定为假无损/可疑的文件移入回收站或隔离区（Ctrl+Shift+D）")
        self.btn_delete_selected = self._button(
            i18n.tr("delete_selected"), self.delete_selected_from_disk, ghost=True,
            i18n_key="delete_selected",
        )
        self.btn_delete_selected.setObjectName("danger")
        self.btn_delete_selected.setToolTip(
            "把选中的音频文件移入系统回收站（Shift+Delete；正在播放的文件不允许删除）"
        )
        outer.addWidget(
            self._action_column(
                "action_col_danger", (self.btn_cleanup, self.btn_delete_selected)
            )
        )

        # ---- 留白：把「视图」列顶到右边缘 ----
        # 前七列是"对曲库做事"，逻辑上一组、贴左；「更多 / 侧栏」是全局辅助入口，
        # 和主流程不是同类，放在最右、与左侧拉开距离，才不会被当成流程的一环。
        # 留白放在这里而不是末尾：末尾留白会让八列全贴左，右侧大片空白却没人用。
        #
        # 用带最小宽度的 spacer 而不是裸 addStretch：裸 stretch 的最小宽是 0，
        # 俄/法语在 1040 窄窗下会把两组压到只剩 6px（就是布局 spacing），
        # 视觉上等于没分组。给一个 24px 下限，保证"左右分明"在任何语言下都成立。
        outer.addWidget(self._action_gap())

        # ---- 第 8 列：视图/工具（贴右，不参与左侧功能流）----
        self.btn_more = self._button(i18n.tr("more"), self._show_more_menu, ghost=True, i18n_key="more")
        self.btn_more.setToolTip("重命名预览、导出报表、隔离区、关于")
        self.btn_more.setMenu(self._build_more_menu())
        # 窄屏救星：收起参数面板，表格独占整宽
        self.btn_toggle_panel = self._button(i18n.tr("sidebar"), self.toggle_settings_panel, ghost=True, i18n_key="sidebar")
        self.btn_toggle_panel.setCheckable(True)
        self.btn_toggle_panel.setToolTip("显示 / 隐藏右侧参数面板（Ctrl+P）")
        outer.addWidget(
            self._action_column(
                "action_col_view", (self.btn_more, self.btn_toggle_panel)
            )
        )

        return bar

    @staticmethod
    def _action_gap(minimum: int = 24) -> QWidget:
        """功能区左右两组之间的弹性留白，带最小宽度。

        宽度策略：Expanding 吃掉所有富余（把右侧组推到最右），
        minimumWidth 兜住下限（窄窗下仍能看出左右分组）。
        """
        gap = QWidget()
        gap.setObjectName("actionGap")
        gap.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        gap.setMinimumWidth(minimum)
        return gap

    def _action_column(self, title_key: str, buttons: tuple) -> QWidget:
        """把一个按钮组包成带小标题的竖列。

        标题用极淡的次级文字色 + 10 px，视觉上明显弱于按钮文字 ——
        它只是分区标签，不该和操作抢注意力。

        列内按钮 ``QSizePolicy`` 横向 Expanding，宽度由本列最长文案决定；
        不同列宽不等是刻意的：硬拉成等宽会让德语「Dateien hinzufügen」
        这类长词被截断。``Maximum`` 保证不抢邻居空间，纵向 ``Expanding``
        让 2 个按钮的列与 3 个按钮的列等高（底边不参差）。
        """
        box = QFrame()
        box.setObjectName("actionColumn")
        box.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Expanding)

        col = QVBoxLayout(box)
        col.setContentsMargins(6, 4, 6, 4)
        col.setSpacing(3)

        label = QLabel(i18n.tr(title_key))
        label.setObjectName("actionColTitle")
        self._i18n_labels[label] = title_key
        col.addWidget(label)

        for btn in buttons:
            btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            col.addWidget(btn)
        # 多出来的高度全部塞到底部留白：按钮始终贴着标题、顶部对齐
        col.addStretch(1)
        return box

    def _build_more_menu(self) -> QMenu:
        """建「更多」下拉菜单（播放 / 处理 / 工具 / 语言 / 主题 / 关于）。

        **播放子菜单放在最前**：R8 约束是「不新增工具栏按钮」，所有播放相关操作只能从这里与播放条进 —— 把它们放在菜单顶部，让「找不到播放控制」的成本最低。

        模式子菜单的标题用 ``pl_mode_sequential``（当前模式名）而不是「播放模式」：菜单标题本身就是状态指示，用户不用展开就能知道现在是什么模式。

        ``lambda _checked=False, k=key: ...`` 的默认参数写法是必需 —— 闭包捕获循环变量，不绑 ``k`` 会让所有动作都用最后一个 key。``_checked`` 是为 ``triggered(bool)`` 的信号签名占位。

        语言与主题子菜单全部用 ``setCheckable`` + ``toggled`` 的**单选**模式：``toggled`` 只在状态真的变化时发，所以「取消勾选的旧项」不会触发一次多余的应用。

        主题项带 ``_theme_swatch`` 色块图标：五种主题的名字（暗夜/浅色/黑胶…）不如一块真实配色的斜向渐变直观。
        """
        menu = QMenu(self)

        # ---- 播放子菜单（R8：不新增工具栏按钮，入口只在这里与播放条）----
        self.play_menu = menu.addMenu(i18n.tr("play_play"))
        self.play_menu.addAction(i18n.tr("play_play"), self.player_toggle)
        self.play_menu.addAction(i18n.tr("play_prev"), self.player_prev)
        self.play_menu.addAction(i18n.tr("play_next"), self.player_next)
        self.play_menu.addSeparator()
        self.play_menu.addAction(
            i18n.tr_format("音量 +{value}", value="1 dB"),
            lambda: self.player_volume_step(1.0),
        )
        self.play_menu.addAction(
            i18n.tr_format("音量 -{value}", value="1 dB"),
            lambda: self.player_volume_step(-1.0),
        )
        self.play_menu.addAction(i18n.tr("play_mute"), self.player_mute)
        self.play_menu.addSeparator()
        self._mode_menu = self.play_menu.addMenu(i18n.tr("pl_mode_sequential"))
        for key in ("sequential", "repeat_one", "repeat_all", "shuffle"):
            action = self._mode_menu.addAction(i18n.tr(f"pl_mode_{key}"))
            action.setCheckable(True)
            action.setChecked(key == str(getattr(self.settings, "playback_mode", "sequential")))
            action.triggered.connect(lambda _checked=False, k=key: self._set_mode_from_menu(k))
        self.play_menu.addSeparator()
        self.play_menu.addAction(i18n.tr("eq_title"), self.toggle_eq_panel)
        self.play_menu.addAction(i18n.tr("sig_panel"), self.toggle_signal_panel)

        self.action_rename = menu.addAction("重命名预览…", self.rename_preview)
        self.action_report = menu.addAction("导出处理报表…", self.export_report)
        menu.addAction("曲库体检…", self.open_health)
        menu.addAction("一键去重…", self.run_dedup)
        menu.addAction("批量导出封面…", self.export_covers)
        menu.addAction("生成文件夹封面", self.run_folder_covers)
        menu.addSeparator()
        menu.addAction("去除选中标题的序号", self._strip_selected_numbers)
        menu.addSeparator()
        self.action_quarantine = menu.addAction("隔离区管理…", self.open_quarantine)
        self.action_spectrum = menu.addAction("查看频谱…", self.show_spectrum)
        # ---- 语言子菜单 ----
        self.lang_menu = menu.addMenu(i18n.tr("menu_language"))
        lang_menu = self.lang_menu
        self._lang_actions: dict[str, object] = {}
        for code in i18n.locale_names():
            action = lang_menu.addAction(i18n.locale_names()[code])
            action.setCheckable(True)
            action.setChecked(code == self.settings.language)
            action.toggled.connect(lambda checked, c=code: self.apply_language(c) if checked else None)
            self._lang_actions[code] = action

        # ---- 主题子菜单 ----
        self.theme_menu = menu.addMenu(i18n.tr("menu_theme"))
        self._theme_actions: dict[str, object] = {}
        for name, palette in theme.THEMES.items():
            action = self.theme_menu.addAction(i18n.tr_theme(name))
            action.setIcon(self._theme_swatch(palette))
            action.setCheckable(True)
            action.setChecked(name == self.settings.theme)
            action.toggled.connect(lambda checked, n=name: self.apply_theme(n) if checked else None)
            self._theme_actions[name] = action

        menu.addSeparator()
        menu.addAction("命令面板…", self.show_command_palette)
        menu.addAction("打开日志目录", self._open_log_dir)
        menu.addSeparator()
        menu.addAction("关于音序管家…", self.show_about)
        return menu

    def _show_more_menu(self) -> None:
        """按钮自带的菜单在点击时弹出。"""
        return None

    @staticmethod
    def _theme_swatch(palette) -> QIcon:
        """主题菜单左侧的小色块：底/强调/辅助色的斜向渐变。"""
        pixmap = QPixmap(18, 18)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing, True)
        gradient = QLinearGradient(0, 0, 18, 18)
        gradient.setColorAt(0.0, QColor(palette.base))
        gradient.setColorAt(0.52, QColor(palette.accent))
        gradient.setColorAt(1.0, QColor(palette.cyan))
        painter.setBrush(gradient)
        painter.setPen(QPen(QColor(palette.line), 1))
        painter.drawRoundedRect(QRectF(0.5, 0.5, 17, 17), 4, 4)
        painter.end()
        return QIcon(pixmap)

    def toggle_settings_panel(self) -> None:
        """显隐右侧面板（详情 / 参数页签）。

        ``btn_toggle_panel.setChecked(visible)`` 同步按钮的勾选态：这个按钮是 ``checkable`` 的，不同步会让按钮显示「已按下」而面板其实已隐藏 —— 反过来也一样。界面上的开关必须是同一个状态的两个视图。
        """
        visible = not self.right_tabs.isVisible()
        self.right_tabs.setVisible(visible)
        self.btn_toggle_panel.setChecked(visible)

    def _button(self, text: str, slot, ghost: bool = False, i18n_key: str = "") -> QPushButton:
        """工具栏按钮工厂。

        用 ``ElidedPushButton`` 而非裸 ``QPushButton``：功能区是八列并列，
        俄/法语在窄窗下会超过可用宽度，裸按钮会把「Добавить файл」硬裁掉
        半个字母，而 ElidedPushButton 画成「Добавить файл…」并保留完整
        tooltip（详情见 ``ui/widgets.py``）。
        """
        btn = ElidedPushButton(text)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setFixedHeight(34)
        if ghost:
            btn.setObjectName("ghost")
        btn.clicked.connect(slot)
        if i18n_key:
            self._i18n_buttons[btn] = i18n_key
            btn.setToolTip(i18n.tr(i18n_key))
        return btn

    def _build_stat_row(self) -> QHBoxLayout:
        """建统计卡片行（总数 / 无损 / 疑似假 / 已处理 / 待复核 …）。

        ``specs`` 是 ``(键, i18n 键, 颜色语义)`` 三元组：颜色用语义名（``fg`` / ``cyan`` / ``bad`` / ``ok`` / ``warn``）而不是色值，因为同一张卡片在五种主题下的实际色不同 —— 语义名到色值的映射在 ``theme`` 里，切主题时卡片会跟着换。

        ``self._stat_cards`` 同时是一个**注册表**：``_refresh_stats`` 靠它按 key 找卡片更新数字，``_i18n_stat_keys`` 则是 ``apply_language`` 重刷标题的依据。两个 dict 分开存，是因为「改数字」与「改标题」的触发时机完全不同。
        """
        row = QHBoxLayout()
        row.setSpacing(8)
        specs = [
            ("total", "stat_total", "fg"),
            ("lossless", "stat_lossless", "cyan"),
            ("suspect", "stat_fake", "bad"),
            ("done", "stat_done", "ok"),
            ("review", "stat_review", "warn"),
            ("failed", "stat_failed", "bad"),
        ]
        for key, title_key, color_name in specs:
            card = StatCard(key, i18n.tr(title_key), color_name)
            self._i18n_stat_keys[key] = title_key
            if key == "suspect":
                card.setToolTip("判定为假无损 / 疑似假无损 / 升频 的数量，点击筛选")
            card.clicked.connect(self._on_stat_clicked)
            self._stat_cards[key] = card
            row.addWidget(card)
        return row

    def _build_table_area(self) -> QWidget:
        """构建列表区：搜索框 + 两个开关 + 规格下拉 + 判定胶囊 + 表格 + 空状态层。

        搜索框直接接 ``proxy.set_text`` 而不是自己遍历 model —— 过滤逻辑全部收在
        代理模型里，model 保持完整数据集，翻页/排序/去重都不受影响。

        「只看无损」「只看问题」两个复选框与下面的判定胶囊是**不同维度**的筛选：
        复选框是粗筛（有无问题），胶囊是针对鉴定结论的精确分组，两者在代理模型里
        是 AND 关系，所以不能合并成一个控件。

        规格下拉按采样率 / 位深 / DSD 分成 9 项。``176.4k+`` 用 ``sr_hi`` 这个区段键
        而不是具体数值，是因为高频 PCM 从 176.4k 到 384k 再到 DSD 都要归到「高规格」，
        逐值枚举会漏。

        判定胶囊用 ``QButtonGroup`` 的 exclusive 保证单选，但点击回调不读 ``checked``
        参数而用 lambda 绑定 key —— ``setChecked(True)`` 同样会发 ``clicked``，读参数
        在程序化设置时会拿到错误的值。列宽优先从 ``settings`` 恢复；``max(24, initial)``
        是防御：旧配置里可能存了 0 或负数（列被拖到极限），直接用会让列彻底消失。

        ``STRETCH_COLUMN`` 单独设成 ``Stretch`` 而不是只开 ``stretchLastSection``：
        后者只在最后一列是窄列时才不留空白，而这里最后一列是宽度可变的备注列，
        必须让「标题」列吃掉剩余宽度才不会在右侧留一片空。

        空状态层挂在 ``table.viewport()`` 上而不是 table 上：挂 table 会被表头与
        滚动条盖住，而且会参与布局把表格挤小。
        """
        area = QWidget()
        layout = QVBoxLayout(area)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        # 存成属性：``_fit_filter_row`` 要读它的 spacing，且要在 resize 时重算。
        self._filter_row_layout = filter_row

        self.search_edit = SearchInput("搜索歌名、歌手、专辑或文件名…")
        self.search_edit.textChanged.connect(self.proxy.set_text)
        # 搜索框是这一行**唯一**的弹性控件（stretch=1）。它必须有硬下限，否则
        # 其它控件的 minimumSizeHint 会把它一路压到 56px —— 连占位提示都显示
        # 不全，等于搜索功能失效。
        #
        # 260（×密度）这个值被 1040 最小窗的算术钉死了：
        #   行宽 624 = 搜索框 + 2 复选框(fr/de 最长 272) + 2 下拉(84×2) + 间距(32)
        #   → 搜索框 = 624 - 272 - 168 - 32 = 152px（fr/de 的天然值正是这个数）
        # 要让搜索框拿到 260，必须从复选框身上省出 108px。省法见
        # ``_fit_filter_row``：窄窗下把两个复选框降级成「只有勾选框 + tooltip」。
        self.search_edit.setMinimumWidth(density.px(260))
        filter_row.addWidget(self.search_edit, 1)

        self.lossless_check = QCheckBox("只看无损")
        self.lossless_check.toggled.connect(self.proxy.set_lossless_only)
        self.problems_check = QCheckBox("只看问题")
        self.problems_check.toggled.connect(self.proxy.set_problems_only)
        # 这两个复选框的文字**不能**只靠 localize_tree 的反向映射：
        # tr_text 的「译文 → 中文原文」表是"先到先得"，一旦某语言的短译文与别的
        # 词条撞字面（如 "Lossless" 同时是统计卡的「无损音源」），第二次遍历就会
        # 把复选框翻成错误的词。所以登记 key，在 apply_language 里显式重设。
        self._i18n_checks: dict[QCheckBox, str] = {
            self.lossless_check: "只看无损",
            self.problems_check: "只看问题",
        }
        filter_row.addWidget(self.lossless_check)
        filter_row.addWidget(self.problems_check)

        self.spec_combo = QComboBox()
        self.spec_combo.setFixedHeight(34)
        # 宽度策略与下面的 tier_combo 完全一致（理由见那段注释）：两个下拉等宽、
        # 上限 96，切语言后按当前语言重算 sizeHint（但受上限夹住，见下方算术）。
        self.spec_combo.setMinimumContentsLength(4)
        self.spec_combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.spec_combo.setMinimumWidth(density.px(82))
        self.spec_combo.setMaximumWidth(density.px(96))
        self.spec_combo.setToolTip("按采样率 / 位深 / DSD 规格筛选列表")
        for label, key in (
            ("全部规格", "all"),
            ("44.1 kHz", "sr44100"),
            ("48 kHz", "sr48000"),
            ("96 kHz", "sr96000"),
            ("176.4k+", "sr_hi"),
            ("DSD", "dsd"),
            ("16 bit", "bit16"),
            ("24 bit", "bit24"),
            ("32 bit+", "bit32"),
        ):
            self.spec_combo.addItem(label, key)
        self.spec_combo.currentIndexChanged.connect(self._on_spec_filter)
        filter_row.addWidget(self.spec_combo)

        # 音质档位下拉：与规格下拉并列，语义是「该档及以上」（见 TIER_RANK）。
        #
        # 宽度三重约束，缺一不可（这一行只有搜索框是弹性的，多占一像素就少
        # 一像素给搜索框，1040 最小窗下曾把搜索框挤到 56px）：
        #   * ``AdjustToContents``：按**当前语言**算 sizeHint。不设时 Qt 用**构造
        #     那一刻**的内容定宽并冻住，切到德语/法语时框内只剩 164px，长项永远
        #     显示省略号。设了之后切语言会重新算。
        #   * ``minimumContentsLength(4)``：把 ``minimumSizeHint`` 从「最长项」
        #     降到「4 个字符」（88px）。这是窄窗能压下去的关键 —— 否则 Qt 认为
        #     最小就要 296px（法语），搜索框直接被压成一条缝。
        #   * ``maximumWidth``：封住上限 96。这一条是**最关键的**：``QHBoxLayout``
        #     把全部负空间都摊给唯一带 stretch 的搜索框（实测：combos 保持
        #     sizeHint 不动、搜索框一路缩到 88px），所以下拉的 **sizeHint** 才是
        #     真正的开销，必须用最大宽夹住 —— 否则法语 sizeHint 296px 会直接吞掉
        #     搜索框。折叠态超长时显示省略号，完整文案在 tooltip 与弹出的列表里
        #     （弹层宽度不受 maximumWidth 限制）。
        self.tier_combo = QComboBox()
        self.tier_combo.setFixedHeight(34)
        self.tier_combo.setMinimumContentsLength(4)
        self.tier_combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.tier_combo.setMinimumWidth(density.px(82))
        self.tier_combo.setMaximumWidth(density.px(96))
        self.tier_combo.setToolTip("按音质档位筛选列表（该档及以上）")
        for label, key in (
            ("全部音质", "all"),
            ("仅 DSD", "dsd"),
            ("母带+", "master"),
            ("Hi-Res+", "hires"),
            ("CD+", "cd"),
            ("无损", "lossless"),
            ("有损", "lossy"),
        ):
            self.tier_combo.addItem(label, key)
        self.tier_combo.currentIndexChanged.connect(self._on_tier_filter)
        filter_row.addWidget(self.tier_combo)
        # 下拉项也要登记 key，理由同上面的复选框：``localize_tree`` 的
        # 「译文 → 中文原文」反查表是"先到先得"，而「无损」的英文正是 "Lossless"、
        # 俄语 "Без потерь"、法语 "Sans perte" —— 与复选框「只看无损」的短译文
        # 完全撞字面。反查会命中「无损音源」（因为 ``stat_lossless`` 先登记），
        # 于是切到中文时下拉项变成「无损音源」、切到俄语时显示成英文 "Lossless"。
        # 登记 key 后由 ``apply_language`` 显式重设，绕开这条启发式。
        self._i18n_combo_items: dict[QComboBox, tuple[str, ...]] = {
            self.tier_combo: (
                "全部音质", "仅 DSD", "母带+", "Hi-Res+", "CD+", "无损", "有损",
            ),
        }
        layout.addLayout(filter_row)

        # 判定筛选胶囊：带数量，点一下即可切换
        self._verdict_filter_items = [
            ("filter_all", "all"),
            ("verdict_true", "true"),
            ("verdict_fake", "fake"),
            ("filter_any", "suspect_any"),
            ("verdict_unknown", "unknown"),
        ]
        self._verdict_key = "all"
        self._verdict_counts: dict[str, int] = {}
        self.verdict_chips: dict[str, QPushButton] = {}
        chip_row = QHBoxLayout()
        chip_row.setSpacing(6)
        self._verdict_group = QButtonGroup(self)
        self._verdict_group.setExclusive(True)
        for label_key, key in self._verdict_filter_items:
            chip = QPushButton(i18n.tr(label_key))
            chip.setObjectName("chip")
            chip.setCheckable(True)
            chip.setFixedHeight(28)
            chip.setCursor(Qt.PointingHandCursor)
            chip.clicked.connect(lambda _checked, k=key: self._select_verdict_filter(k))
            self._verdict_group.addButton(chip)
            self.verdict_chips[key] = chip
            chip_row.addWidget(chip)
        self.verdict_chips["all"].setChecked(True)
        chip_row.addStretch(1)
        layout.addLayout(chip_row)

        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setItemDelegate(TrackDelegate(self.table))
        self.table.setSortingEnabled(True)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.ExtendedSelection)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(density.px(34))
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().setStretchLastSection(False)
        saved_widths = (
            list(self.settings.column_widths)
            if self.settings.view_state_saved
            else []
        )
        for index, (_, _, width) in enumerate(COLUMNS):
            initial = saved_widths[index] if index < len(saved_widths) else width
            self.table.setColumnWidth(index, max(24, initial))
        self.table.horizontalHeader().setSectionResizeMode(STRETCH_COLUMN, QHeaderView.Stretch)
        hidden = (
            set(self.settings.hidden_columns)
            if self.settings.view_state_saved
            else set(HIDDEN_BY_DEFAULT)
        )
        for index in range(len(COLUMNS)):
            self.table.setColumnHidden(index, index in hidden)
        if self.settings.view_state_saved and self.settings.sort_column >= 0:
            order = (
                Qt.DescendingOrder
                if self.settings.sort_order == 1
                else Qt.AscendingOrder
            )
            self.table.sortByColumn(self.settings.sort_column, order)
        self.table.horizontalHeader().setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.horizontalHeader().customContextMenuRequested.connect(self._header_menu)
        # FR-UI-001：双击 = 起播（编辑标签迁移到 Ctrl+E 与右键首项）
        self.table.doubleClicked.connect(lambda _index: self.play_current_row())
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.selectionModel().selectionChanged.connect(self._on_selection_changed)

        # 空列表引导层：铺在 viewport 上，随尺寸变化自适应
        self.empty_state = EmptyState(parent=self.table.viewport())
        self.table.viewport().installEventFilter(self)
        self.empty_state.setGeometry(self.table.viewport().rect())

        layout.addWidget(self.table, 1)
        return area

    def eventFilter(self, obj, event):  # noqa: N802
        """应用级事件过滤器：表格视口重排 + 空格键播放。

        两条职责混在一起是因为它们都需要「拿到全局事件」：视口 ``Resize`` 要同步
        空状态层几何（Qt 没有为 viewport 提供 resize 信号）；空格键必须走应用级
        过滤器 —— ``QTableView`` 把空格当「切换选中」，``QShortcut`` 又抢不过
        正在聚焦的输入框，只有在这里判断焦点控件身份，才能做到「表格里按空格播歌、
        搜索框里按空格打空格」。

        ``isActiveWindow()`` 与 ``_space_should_play`` 两个条件缺一不可：前者防止
        迷你条/托盘窗口在后台时抢走别的程序的空格，后者防止在输入框里打字触发播放。
        """
        if obj is self.table.viewport() and event.type() == QEvent.Resize:
            self.empty_state.setGeometry(self.table.viewport().rect())
        # 空格 = 播放/暂停。走应用级过滤器是因为 QTableView 会把空格当成
        # 「切换选中」，QShortcut 又抢不过输入框 —— 只有在这里判断焦点控件身份
        # 才能做到「表格里按空格播歌、搜索框里按空格打空格」。
        if (
            event.type() == QEvent.KeyPress
            and getattr(self, "player_bridge", None) is not None
            and event.key() == Qt.Key_Space
            and event.modifiers() == Qt.NoModifier
            and self.isActiveWindow()
            and self._space_should_play(QApplication.focusWidget())
        ):
            self.player_toggle()
            return True
        return super().eventFilter(obj, event)

    def _enforce_table_min_height(self) -> None:
        """计算表格「期望」最小高度 = 表头 + 10 行。

        这里只算期望值，不直接写进 ``setMinimumHeight`` —— 小窗下布局给不出
        这么高时硬写会让表格溢出父容器、被裁掉半截（QA-UI-02）。真正生效的
        下限由 ``_sync_table_min_height`` 夹到父容器可用高度。
        """
        try:
            metrics = self.table.fontMetrics()
            row_h = max(
                self.table.verticalHeader().defaultSectionSize(),
                metrics.height() + density.px(14),
            )
            header_h = max(
                self.table.horizontalHeader().height(), metrics.height() + density.px(8)
            )
            self._table_desired_height = header_h + row_h * 10
        except Exception:  # noqa: BLE001 - 估算失败退回固定值
            self._table_desired_height = 320
        self._sync_table_min_height()

    def _sync_table_min_height(self) -> None:
        """把表格 ``minimumHeight`` 夹到父容器**真实可用高度**，杜绝溢出裁切。

        ``table.height() >= table.minimumHeight()`` 是几何恒等式（永远为真），
        小窗下表格会比父容器还高、被 Qt 按父矩形裁掉。这里反向计算：父容器
        高度减去过滤行/判定胶囊等非表格项（用布局 item 的实际 geometry，
        不硬编码每项），得到表格真正能占的高度，再取
        ``min(期望10行高度, 可用高度)`` 作为下限。
        """
        desired = int(getattr(self, "_table_desired_height", 320))
        area = self.table.parentWidget()
        layout = area.layout() if area is not None else None
        if area is None or layout is None:
            self.table.setMinimumHeight(desired)
            return
        # 先松开旧下限：否则上次记住的高下限会把父容器几何撑住，算出来的
        # 「可用高度」还是旧值（1420×880 会残留 300 → 仍然裁切 35px）。
        self.table.setMinimumHeight(0)
        central = self.centralWidget()
        if central is not None and central.layout() is not None:
            central.layout().activate()
        layout.activate()
        used = 0
        for index in range(layout.count()):
            item = layout.itemAt(index)
            widget = item.widget()
            if widget is self.table:
                continue
            if widget is not None and not widget.isVisible():
                continue
            used += max(0, item.geometry().height())
        margins = layout.contentsMargins()
        used += (
            margins.top()
            + margins.bottom()
            + layout.spacing() * max(0, layout.count() - 1)
        )
        available = max(0, area.height() - used)
        self.table.setMinimumHeight(max(0, min(desired, available)))
        layout.activate()

    def _build_bottom_area(self) -> QWidget:
        """底部三栏：左运行日志 / 中歌词 / 右信号路径（各 1/3，可拖）。"""
        wrapper = QWidget()
        layout = QVBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        head = QHBoxLayout()
        head.addWidget(SectionHeader("运行日志", "识别失败的具体原因都在这里"))
        head.addStretch(1)
        self.btn_log_toggle = QPushButton("收起")
        self.btn_log_toggle.setObjectName("smallGhost")
        self.btn_log_toggle.setCursor(Qt.PointingHandCursor)
        self.btn_log_toggle.setFixedHeight(22)
        self.btn_log_toggle.clicked.connect(self._toggle_log)
        head.addWidget(self.btn_log_toggle)
        self.btn_log_clear = QPushButton("清空")
        self.btn_log_clear.setObjectName("smallGhost")
        self.btn_log_clear.setCursor(Qt.PointingHandCursor)
        self.btn_log_clear.setFixedHeight(22)
        self.btn_log_clear.clicked.connect(lambda: self.log_view.clear())
        head.addWidget(self.btn_log_clear)
        layout.addLayout(head)

        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("logView")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(3000)
        self.log_view.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.log_view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        layout.addWidget(self.log_view)

        # 底部三栏（v1.6.1 用户反馈）：左运行日志 / 中歌词 / 右信号路径，
        # 各 1/3 起步、可拖；播放条「≈」开关只控制右栏可见性。
        from PySide6.QtWidgets import QSplitter

        bottom = QSplitter(Qt.Horizontal)
        bottom.setChildrenCollapsible(False)
        bottom.setHandleWidth(6)
        bottom.addWidget(wrapper)
        bottom.addWidget(self.player_lyrics)
        bottom.addWidget(self.player_signals)
        bottom.setStretchFactor(0, 1)
        bottom.setStretchFactor(1, 1)
        bottom.setStretchFactor(2, 1)
        bottom.setSizes([400, 400, 400])
        # 初始可见性跟设置走（播放条「≈」开关共享这个状态）：
        # 面板曾是独立折叠区，并入三栏后这行初始化不能丢，否则设置里存了
        # 「隐藏」启动时却显示，开关状态与面板事实不一致。
        self.player_signals.setVisible(
            bool(getattr(self.settings, "playback_signal_panel_visible", False))
        )
        self._log_splitter = bottom
        return bottom

    def _toggle_log(self) -> None:
        """折叠 / 展开运行日志，只隐藏文本区、保留标题行与两个按钮。

        按钮文案跟随 ``isVisible()`` 的实际结果而不是对旧文案取反：日志区还可能
        被底部三栏的拖动或「清空」等操作间接改可见性，按事实说话才不会出现
        「按钮写着展开但日志已经在显示」。
        """
        visible = not self.log_view.isVisible()
        self.log_view.setVisible(visible)
        self.btn_log_toggle.setText(
            i18n.tr_text("收起") if visible else i18n.tr_text("展开")
        )

    def _init_shortcuts(self) -> None:
        """集中注册全部快捷键（17 个），并装上空格键所需的应用级过滤器。

        撤销（Ctrl+Z）挂在 ``self.table`` 且用 ``WidgetWithChildrenShortcut``，
        而不是挂在窗口上：窗口级会连设置面板的输入框一起吃掉，用户在参数输入框里
        按 Ctrl+Z 想撤销打字却变成撤销标签编辑。

        ``Ctrl+E`` 保持「编辑标签」、均衡器改用 ``Ctrl+Shift+E``：双击编辑迁移到
        ``Ctrl+E`` 后若把 EQ 留在原键位上，老用户的手指记忆会被改掉（TC-GUI-05）。

        末尾 ``installEventFilter(self)`` 是空格键播放的**必要条件** —— 少了这行，
        ``eventFilter`` 里那段判断永远不会被调用，空格就没有任何效果。
        """
        QShortcut(QKeySequence.Open, self, self.add_folder)
        QShortcut(QKeySequence.Delete, self, self.remove_selected)
        QShortcut(QKeySequence("Shift+Delete"), self, self.delete_selected_from_disk)
        undo = QShortcut(QKeySequence.Undo, self.table)
        undo.setContext(Qt.WidgetWithChildrenShortcut)
        undo.activated.connect(self.undo_last_tag_edit)
        QShortcut(QKeySequence("Ctrl+Return"), self, self.run_auto)
        # Ctrl+E 保持「编辑标签」（双击语义迁移后的替代入口，TC-GUI-05）；
        # EQ 面板改用 Ctrl+Shift+E，避免抢掉老用户的手指记忆
        QShortcut(QKeySequence("Ctrl+E"), self, self.edit_selected)
        QShortcut(QKeySequence("Ctrl+Shift+E"), self, self.toggle_eq_panel)
        QShortcut(QKeySequence("Ctrl+K"), self, self.show_command_palette)
        QShortcut(QKeySequence("Ctrl+P"), self, self.toggle_settings_panel)
        QShortcut(QKeySequence("Ctrl+S"), self, self.settings_panel.save)
        QShortcut(QKeySequence("Ctrl+Shift+D"), self, self.run_cleanup)
        QShortcut(QKeySequence("F1"), self, self.show_about)
        # 播放快捷键（空格在 eventFilter 里处理，避免抢掉输入框的空格）
        QShortcut(QKeySequence("Ctrl+Left"), self, self.player_prev)
        QShortcut(QKeySequence("Ctrl+Right"), self, self.player_next)
        QShortcut(QKeySequence("Ctrl+Up"), self, lambda: self.player_volume_step(1.0))
        QShortcut(QKeySequence("Ctrl+Down"), self, lambda: self.player_volume_step(-1.0))
        QShortcut(QKeySequence("Ctrl+L"), self, self.show_lyrics_tab)
        # 定位到正在播放的曲目（列表自动定位之外的手动入口）
        QShortcut(QKeySequence("Ctrl+Shift+P"), self, self._locate_playing)
        # 空格是全局键，需要应用级过滤器（受焦点的控件会把空格吃掉）
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def detach_global_event_filter(self) -> None:
        """把本窗口从 QApplication 的事件过滤器链上摘下来。

        为什么必须显式摘：``__init__`` 为空格键播放调了
        ``app.installEventFilter(self)``，而 ``QApplication`` 是全进程单例，
        它持有的是强引用。窗口被销毁（``deleteLater`` 或 Python 侧引用归零）后，
        Qt 不会自动把过滤器从应用对象上摘掉 —— 之后每个事件仍会进
        ``eventFilter``，里面访问 ``self.table.viewport()`` 就踩到已释放的
        C++ 对象，表现是 Qt 内部死循环或段错误（faulthandler 栈正停在
        ``eventFilter``，伴随 ``invalid frame``）。

        重复调用安全：``removeEventFilter`` 对未注册对象是空操作。
        """
        app = QApplication.instance()
        if app is not None:
            try:
                app.removeEventFilter(self)
            except RuntimeError:
                # C++ 侧对象已先行释放时 PySide6 会抛，此时过滤器随对象一起没了
                pass

    def show_lyrics_tab(self) -> None:
        """聚焦底部歌词栏（Ctrl+L；歌词已并入底部三栏）。"""
        self.player_lyrics.setVisible(True)
        self.player_lyrics.setFocus()

    def show_queue_tab(self) -> None:
        """队列并入主表格后，"查看队列"等价于回到列表（有播放曲目则直接定位过去）。"""
        self.table.setFocus()
        if self.model.playing_row() >= 0 and self._scroll_to_row(self.model.playing_row()):
            return
        self.table.scrollToTop()

    def _space_should_play(self, widget) -> bool:
        """空格是否应该触发播放：输入框/按钮/勾选框聚焦时必须让位。"""
        from PySide6.QtWidgets import (
            QAbstractButton,
            QAbstractSpinBox,
            QLineEdit,
            QPlainTextEdit,
            QTextEdit,
        )

        if widget is None:
            return True
        return not isinstance(
            widget, (QLineEdit, QPlainTextEdit, QTextEdit, QAbstractSpinBox, QAbstractButton)
        )

    def _apply_adaptive_layout(self) -> None:
        """底部三栏高度随窗口高度自适应，并保证表格永不超出父容器。

        底部取窗口高度约 22%，夹在 110~360 px（两端都过 ``density.px``）。
        下限写 110 而不是更高：底部
        三栏自身 ``minimumSizeHint``（歌词面板 140）会把实际高度自然抬到
        ~158，写 110 只是不主动压得更矮，避免与子面板最小高度打架。小窗时
        优先把高度让给表格，最大化时日志/歌词/信号路径能多显示内容。改完
        底部后**立即**按真实可用高度重算表格下限（``_sync_table_min_height``），
        从根上消除「表格 minimumHeight 比父容器还高 → 被裁掉半截」的溢出问题。
        构造期 ``_bottom_area`` 尚未创建，用 getattr 守卫。

        比例本身也乘密度：0.88 下 880 高的底部从 193 降到 170。这 23 px 不是
        顺手多缩的 —— 它正好是表格从 9 行变 10 行的差额，不缩就交不了差。
        """
        bottom = getattr(self, "_bottom_area", None)
        if bottom is None:
            return
        # 比例本身也乘密度：0.88 下 880 高的底部从 193 降到 170，这 23 px 正是
        # 表格从 9 行变 10 行的关键差额。上下界同时过 px()，保持"夹取"语义。
        ratio = 0.22 * density.current()
        low = density.px(110)
        high = density.px(360)
        target = max(low, min(high, int(self.height() * ratio)))
        if bottom.height() != target:
            bottom.setFixedHeight(target)
        # 先把新的底部高度落进布局，再按真实几何约束表格下限
        central = self.centralWidget()
        if central is not None and central.layout() is not None:
            central.layout().activate()
        self._sync_table_min_height()

    def resizeEvent(self, event) -> None:  # noqa: N802
        """窗口尺寸变化：底部三栏高度自适应 + 表格下限重算。

        立刻算一次是为了响应快（拖动过程中即时跟随），再排一次 0 延时重算是为了
        正确：``resizeEvent`` 触发时子布局往往还没按新尺寸重排，此刻量到的父容器
        高度仍是旧值，会把偏高的下限写回去、继续裁切。事件循环下一拍几何稳定后
        再量才是真值。

        ``QTimer`` 用惰性创建 + ``setSingleShot``：resize 事件在拖拽时每秒几十次，
        每次都 new 一个 timer 会不断产生垃圾对象。
        """
        super().resizeEvent(event)
        # 立即先算一次（响应快），再排一次 0 延时重算：resizeEvent 触发时
        # 子布局可能还没按新尺寸重排，立刻量到的父容器高度是旧值（会残留
        # 高下限 → 仍裁切）。事件循环下一拍几何稳定后再量才是真值。
        self._apply_adaptive_layout()
        # 行宽变了：复选框该展开还是该收缩成方框，要跟着重新判。
        self._fit_filter_row()
        timer = getattr(self, "_adaptive_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(0)
            timer.timeout.connect(self._apply_adaptive_layout)
            # 0 延时那一拍几何才稳定，复选框收缩/展开要在这时才能量准。
            timer.timeout.connect(self._fit_filter_row)
            self._adaptive_timer = timer
        timer.start()

    def showEvent(self, event) -> None:  # noqa: N802
        """窗口显示：补做三件必须在窗口可见后才能生效的初始化。

        三件事都用 ``_xxx_done`` 标记做成「只做一次」：``showEvent`` 会在最小化
        还原、从托盘唤回、切换迷你条时反复触发，重复执行会反复弹独占提示、
        反复重建标题栏句柄。

        整窗透明度必须在这里再应用一次 —— 个别平台在 ``show()`` 之前设置会被丢弃，
        重设是幂等的，没有副作用。

        ``player_bridge.start()`` 也是幂等调用，放在这里是为了覆盖「启动时窗口
        被隐藏、用户从托盘唤回」这条路径：那时构造期的 start 可能已经因窗口不可见
        而空转。
        """
        super().showEvent(event)
        # 个别平台在 show() 之前设置的整窗透明度会被丢掉，这里再应用一次（幂等）
        self._apply_ui_opacity(self._stored_ui_opacity())
        # 幂等启动轮询（最小化/托盘/迷你条期间也保持 active，见 hideEvent）
        if getattr(self, "player_bridge", None) is not None:
            self.player_bridge.start()
        if not getattr(self, "_exclusive_notice_done", False):
            self._exclusive_notice_done = True
            self._maybe_announce_exclusive()
        if not getattr(self, "_titlebar_done", False):
            from .win_effects import apply_dark_titlebar

            apply_dark_titlebar(int(self.winId()))
            self._titlebar_done = True

    def _maybe_announce_exclusive(self, force: bool = False) -> None:
        """切到「独占 / 宽松独占」时说明它会绕开系统音量并抢占设备。

        为什么必须提醒：独占模式下 PortAudio 直接以设备原生格式开流，
        声音不经过 Windows 混音器，**系统音量滑块随之失效**，只能靠播放条上的
        软件音量（``playback_volume_db``）调；同时其它程序会没声音。
        不提醒的话用户只会觉得「一开独占就特别大声，而且音量键不管用」。

        ``force=True``：用户刚刚主动切到独占 —— 每次切换都提醒一遍；
        ``force=False``：启动时的一次性检查（老配置升级上来可能就是独占）。
        离屏/无人值守环境（自动化测试）不弹窗，否则会把用例卡死。
        """
        if not force and bool(getattr(self.settings, "playback_exclusive_notice_shown", False)):
            return
        mode = str(getattr(self.settings, "playback_output_mode", "") or "")
        if mode not in ("exclusive", "exclusive_strict"):
            return
        if os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen":
            return
        try:
            box = QMessageBox(self)
            box.setWindowTitle(i18n.tr("exclusive_notice_title"))
            box.setIcon(QMessageBox.Information)
            box.setText(i18n.tr("exclusive_notice_text"))
            keep = box.addButton(i18n.tr("exclusive_notice_keep"), QMessageBox.AcceptRole)
            back = box.addButton(i18n.tr("exclusive_notice_back"), QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is back:
                self.settings.playback_output_mode = "shared"
                self.settings.playback_exclusive = False
                self._last_output_mode = "shared"
                self.settings_panel.load_from(self.settings)
                if getattr(self, "player_bridge", None) is not None:
                    self.player_bridge.set_output_mode("shared")
                self._refresh_signal_panel()
                self._append_log("INFO", "已改回共享输出（不再独占设备）")
            elif box.clickedButton() is keep:
                self._append_log(
                    "INFO",
                    "输出模式：独占（会抢占其它应用的声音，停止/暂停即释放；"
                    "系统音量失效，请用播放条音量）",
                )
        finally:
            self.settings.playback_exclusive_notice_shown = True
            try:
                self.settings.save()
            except OSError as exc:  # noqa: BLE001 - 落盘失败不该挡住启动
                self._append_log("WARN", f"保存独占说明状态失败：{exc}")

    def hideEvent(self, event) -> None:  # noqa: N802
        """窗口隐藏：**刻意什么都不做**，尤其不停播放轮询。

        最小化、隐藏到托盘、切到迷你条都会走到这里。``engine.poll()`` 是 EOF 自动
        续播、队列推进、state / track / position 事件回传界面的唯一通道，停掉它
        用户感知到的就是「最小化之后播放失效」。

        轮询本身只是每 100 ms 读一次快照，开销可以忽略，没有性能理由停它。
        这里保留空实现是为了把「为什么不停」写在代码现场，避免后人以为是漏写。
        """
        super().hideEvent(event)
        # 最小化 / 隐藏到托盘 / 切到迷你条时**绝不**停轮询：
        # engine.poll() 是 EOF 自动续播、队列推进、state/track/position 事件
        # 回传界面的唯一通道。停掉它 = 用户感知的「最小化后播放失效」。
        # 轮询本身只是每 100 ms 读一次快照，开销可以忽略。

    # ------------------------------------------------------------ 导入

    def add_files(self) -> None:
        """文件对话框导入音频文件。

        ``last_folder`` 取首个文件的父目录：多选时用户通常从同一个目录里挑，
        下次打开对话框就能落回原地，比记住「上次选的最后一个目录」更符合直觉。

        这里不直接读文件，一律走 ``_start_scan`` —— 标签解析、CUE 展开、SACD ISO
        探测都重，必须在工作线程里做，主线程只负责收集路径。
        """
        files, _ = QFileDialog.getOpenFileNames(
            self,
            i18n.tr_text("选择音频文件"),
            self.settings.last_folder or "",
            i18n.tr_text(AUDIO_FILE_FILTER),
        )
        if files:
            self.settings.last_folder = str(Path(files[0]).parent)
            self._start_scan([Path(f) for f in files])

    def add_folder(self) -> None:
        """目录对话框导入整个音乐文件夹（是否递归由设置里的开关决定）。"""
        folder = QFileDialog.getExistingDirectory(
            self, i18n.tr_text("选择音乐文件夹"), self.settings.last_folder or ""
        )
        if folder:
            self.settings.last_folder = folder
            self._start_scan([Path(folder)])

    def resume_unfinished_task(self) -> None:
        """启动时检查未完成任务，征得同意后只续跑 pending/failed 的曲目。

        为什么放在启动而不是「打开某个菜单才查」：中断（关窗/断电/强杀）之后
        用户重开软件的第一诉求就是「接着刚才的做」，藏在菜单里等于没做。

        为什么只提示最近一个任务（``records[0]``）：多个未完成任务同时弹窗会
        变成连环对话框，用户只会乱点；按 ``updated_at`` 取最新那个，正好对应
        「我刚才在做的那个」。

        为什么先 ``refresh_staleness`` 再挑路径：源文件被编辑/删除之后，上一轮
        的处理结论已不可信。不先刷新的话用户点了「继续」会拿到一堆 FAILED，
        而这明明是「不该重跑」的情况 —— ``task_resume_empty`` 就是为它准备的。

        为什么不信任 ``refresh_staleness`` 的结果而再查一次 ``exists()``：
        ``refresh_staleness`` 只改状态、不删项，传给扫描线程的路径必须是真实
        存在的，否则 ScanWorker 会为每个不存在的路径各产生一条错误行。
        """
        store = TaskStore()
        records = store.unfinished()
        if not records:
            # 没有待续跑任务是最常见的启动路径，必须绝对安静：不弹窗、不写日志，
            # 否则每次开软件都要被一条「没有未完成任务」打扰。
            return
        record = records[0]
        changed = refresh_staleness(record)
        if changed > 0:
            # 必须把刷新后的状态落盘，否则下次启动又从磁盘读回原来的 pending，
            # 于是「没有可继续处理的文件」会每次开机弹一次，永远消不掉 ——
            # 用户会认为软件坏了。落盘之后 has_pending 变假，该任务自然不再提示。
            try:
                store.save(record)
            except OSError:
                # 存档目录不可写（只读介质/权限）时降级：仍然按本次判定继续，
                # 只是下次还会再提示一遍。弹不出来只是体验问题，不该阻断启动。
                self._append_log("WARNING", f"任务 {record.id} 的续跑状态未能保存")
        runnable = [
            Path(item.path)
            for item in record.items
            if item.status in (ITEM_PENDING, ITEM_FAILED) and Path(item.path).exists()
        ]
        title = i18n.tr("task_resume_title")
        if not runnable:
            QMessageBox.information(self, title, i18n.tr("task_resume_empty"))
            return
        if changed > 0:
            # 有文件被判 stale：必须让用户知道它们被跳过了，否则「明明有 10 个
            # 没跑完，怎么只续了 7 个」会变成一个没人解释得清的疑问。
            # 只写日志、不改状态栏：这里马上要继续扫描，状态栏得留给扫描进度，
            # 写「没有可继续的文件」会和「正在扫描」直接矛盾。
            self._append_log(
                "INFO", f"续跑任务 {record.id}：{changed} 个文件已改动或已删除，跳过")
        if not self._confirm_resume(len(runnable)):
            self._append_log("INFO", f"用户选择稍后处理任务 {record.id}")
            return
        self._resume_record = record
        self._append_log("INFO", f"继续任务 {record.id}：{len(runnable)} 个待处理文件")
        self._start_scan(runnable)

    def _confirm_resume(self, count: int) -> bool:
        """弹出「是否继续上次任务」对话框，返回用户是否选了「继续」。

        为什么不直接用 ``QMessageBox.question(...)``：那个静态方法只接受标准
        按钮（Yes/No），按钮上的字就固定成 Qt 自己的语言，``task_resume_continue``
        与 ``task_resume_later`` 两个词条等于白翻译 —— 界面 8 种语言、唯独对话框
        按钮是英文，比不翻译更难看。所以这里用实例 + ``addButton`` 自定义文案。

        为什么单独抽成一个方法：``exec()`` 会开嵌套事件循环，离屏测试里调用会
        一直阻塞。抽出来之后用例只要替换本方法即可，不必去 mock Qt 的静态入口，
        也不会误伤 ``QMessageBox.information`` 那条分支。
        """
        box = QMessageBox(self)
        box.setWindowTitle(i18n.tr("task_resume_title"))
        box.setIcon(QMessageBox.Question)
        box.setText(i18n.tr_format("task_resume_text", n=count))
        continue_button = box.addButton(
            i18n.tr("task_resume_continue"), QMessageBox.AcceptRole)
        box.addButton(i18n.tr("task_resume_later"), QMessageBox.RejectRole)
        box.exec()
        return box.clickedButton() is continue_button

    def _start_scan(self, paths: list[Path]) -> None:
        """启动扫描线程，把路径展开成 Track 列表。

        单实例守卫是必须的：``scan_worker`` 只保留一个引用，前一次还在跑时再启动
        会把引用覆盖掉，旧线程的 ``finishedScan`` 仍然会打进来，导致列表重复插入
        或统计错乱。

        ``discovered`` 只更新状态栏文字、不逐条建行：一边扫一边往模型里塞行会让
        表格在几万首歌时反复重排，用户看到的是一路抽搐的滚动条，而不是进度。
        """
        if self.scan_worker is not None and self.scan_worker.isRunning():
            QMessageBox.information(self, "请稍候", "正在扫描上一批文件，请等待完成。")
            return
        self.brand_bar.set_status("扫描中", theme.CYAN)
        self.status_hint.setText(i18n.tr_text("正在扫描…"))
        self.scan_worker = ScanWorker(paths, self.settings.recursive_scan)
        self.scan_worker.discovered.connect(
            lambda n: self.status_hint.setText(
                i18n.tr_format("正在扫描… 已发现 {n} 个音频", n=n)
            )
        )
        self.scan_worker.finishedScan.connect(self._on_scan_finished)
        self.scan_worker.failed.connect(self._on_scan_failed)
        self.scan_worker.start()

    def _on_scan_failed(self, message: str) -> None:
        """扫描线程异常：日志 + 状态栏 + 明确弹窗，避免用户只看到空列表。"""
        self._append_log("ERROR", f"导入失败：{message}")
        self.brand_bar.set_status("导入失败", theme.BAD)
        self.status_hint.setText(i18n.tr_format("导入失败：{message}", message=message))
        QMessageBox.warning(
            self,
            "导入失败",
            "文件未能导入：\n"
            f"{message}\n\n"
            "若为 SACD ISO，请确认 assets/tools/sacd_extract.exe 未被安全软件拦截。",
        )

    def _on_scan_finished(self, tracks: list[Track]) -> None:
        """扫描完成：先替换过期记录，再按路径去重后入库。

        顺序不能反。旧版本把 SACD ISO 记成一行「不支持 / 失败」，重新导入时若直接
        按路径去重，新展开的 12 条分轨会因为「同路径已存在」被全部丢掉，列表里
        只剩那条旧的失败行 —— 用户看到的就是「重新导入没反应」。

        因此先算出 ``stale``：同路径且（状态是失败/不支持，或旧行是尚未展开的整轨
        而新结果已经展开出分轨），把它们移掉再走常规去重。

        ``expanded_paths`` 只统计真的带 ``cue_track`` 的新条目，这样「整轨行 → 分轨行」
        的替换有依据，而「分轨行 → 整轨行」不会被误替换。

        自动对齐确认延到 ``QTimer.singleShot(0)``：立刻弹窗时表格还没画出这些行，
        用户根本不知道自己在确认哪些文件的歌名。
        """
        if not tracks:
            self._append_log("WARNING", "没有找到可导入的音频文件")
            self.status_hint.setText(i18n.tr_text("没有找到可导入的音频文件"))
            self.brand_bar.set_status("就绪", theme.FG_DIM)
            return
        # 续跑任务的状态回写必须放在上面的空结果判断**之后**：扫描空结果时
        # 提前 return，若把这段提到前面，``_resume_record`` 就会残留下来，
        # 下一次普通导入会莫名其妙地套用上一次任务的 done/failed 状态。
        if self._resume_record is not None:
            record, self._resume_record = self._resume_record, None
            apply_statuses(record, tracks)
            self._append_log(
                "INFO",
                f"已恢复任务 {record.id}，跳过 {record.done_count} 个已完成项",
            )
        incoming = {str(t.path).lower() for t in tracks}
        # 旧版本把 SACD ISO 记成「不支持/失败」的一行；重新导入时若只按路径去重，
        # 12 个新分轨会被全部当成重复丢掉，列表里只剩旧失败行。
        # 因此先替换「同路径的失败/不支持行」，以及「同路径尚未展开的整轨行」。
        expanded_paths = {
            str(t.path).lower() for t in tracks if t.cue is not None and t.cue_track is not None
        }
        stale = [
            t for t in self.model.tracks()
            if str(t.path).lower() in incoming
            and (
                t.status in (TrackStatus.FAILED, TrackStatus.UNSUPPORTED)
                or (t.cue_track is None and str(t.path).lower() in expanded_paths)
            )
        ]
        if stale:
            self.model.remove_tracks(stale)
            self._append_log("INFO", f"替换 {len(stale)} 条旧的失败/未展开记录")

        existing = {str(t.path).lower() for t in self.model.tracks()}
        fresh = [t for t in tracks if str(t.path).lower() not in existing]
        duplicates = len(tracks) - len(fresh)
        self.model.add_tracks(fresh)
        unsupported = sum(1 for t in fresh if t.status is TrackStatus.UNSUPPORTED)
        self._append_log(
            "INFO",
            f"导入 {len(fresh)} 个文件"
            + (f"，跳过 {duplicates} 个重复项" if duplicates else "")
            + (f"，{unsupported} 个不支持" if unsupported else ""),
        )
        self._refresh_stats()
        self.brand_bar.set_status("就绪", theme.FG_DIM)

        aligned = [t for t in fresh if t.auto_aligned]
        if aligned:
            # 等表格先画出来再弹窗：用户能直接看到哪些行的歌名被自动对齐了
            QTimer.singleShot(
                0, lambda rows=aligned: self._confirm_auto_alignment(rows)
            )

    def _confirm_auto_alignment(self, tracks: list[Track]) -> None:
        """导入后确认「占位符标签按文件名对齐」是否写回文件。

        扫描时对齐只改内存里的 ``working``，文件里的原始标签仍是 ``Track 01``
        这类占位符。保存才落盘；不保存则把 ``working`` 还原，列表恢复未对齐的样子。
        """
        if not tracks:
            return
        if self.worker is not None and self.worker.isRunning():
            # 正在跑批处理时不要插一个写任务，对齐结果先留在列表里
            self._append_log(
                "INFO",
                f"{len(tracks)} 个文件的占位符标签已按文件名对齐"
                "（暂存列表中，可用「全部确认保存」写入）",
            )
            return

        box = QMessageBox(self)
        box.setWindowTitle("文件名与歌名已对齐")
        box.setIcon(QMessageBox.Question)
        box.setText(
            f"导入的 {len(tracks)} 个文件，标签里的歌名（或歌手）是"
            "「Track 01」「Unknown」这类占位内容，已按文件名自动对齐。"
            "当前只改列表显示，文件本身还没改动。"
        )
        preview = (
            "、".join(t.path.name for t in tracks[:3])
            if i18n.current() in ("zh_CN", "zh_TW")
            else ", ".join(t.path.name for t in tracks[:3])
        )
        if len(tracks) > 3:
            preview = i18n.tr_format(
                "{names} 等 {count} 个", names=preview, count=len(tracks)
            )
        box.setInformativeText(
            i18n.tr_format(
                "示例：{preview}\n\n"
                "「保存到文件」会把对齐后的歌名/歌手写入音频标签（写入前自动备份）；\n"
                "「不保存」会还原为文件原有的占位符标签，列表恢复未对齐的样子。",
                preview=preview,
            )
        )
        save_btn = box.addButton("保存到文件", QMessageBox.AcceptRole)
        revert_btn = box.addButton("不保存，还原", QMessageBox.RejectRole)
        box.setDefaultButton(save_btn)
        box.setEscapeButton(revert_btn)
        box.exec()

        if box.clickedButton() is save_btn:
            self._append_log("INFO", f"按文件名对齐：写入 {len(tracks)} 个文件的标签")
            self._start_worker(
                BatchOptions(
                    match_online=False,
                    clean_watermark=False,
                    write_tags=True,
                    fetch_lyrics=False,
                    do_rename=False,
                    ensure_covers=False,
                    write_only=True,
                ),
                tracks=tracks,
            )
            return

        for track in tracks:
            track.reset_working()
            track.auto_aligned = False
            track.notes = [
                n for n in track.notes
                if not n.startswith("占位符标签已按文件名补全")
            ]
            self.model.refresh_row(track)
        self._refresh_stats()
        self._append_log("INFO", f"已还原 {len(tracks)} 个文件的原始标签（未写入磁盘）")
        # 再从磁盘重读一遍，确保列表与文件里的原始标签完全一致。
        # 重扫时 auto_align=False，不会再弹对齐确认，不会形成死循环。
        self._rescan_without_alignment(tracks)

    def _rescan_without_alignment(self, tracks: list[Track]) -> None:
        """重读这些文件的磁盘标签，且不触发「占位符按文件名对齐」。"""
        targets = [
            t for t in tracks
            if t.cue_track is None and t.path.exists()
        ]
        if not targets:
            return
        if (
            self.revert_scan_worker is not None
            and self.revert_scan_worker.isRunning()
        ):
            return
        self._revert_targets = targets
        self.brand_bar.set_status("还原中", theme.CYAN)
        self.status_hint.setText(i18n.tr_text("正在重新读取原始标签…"))
        self.revert_scan_worker = ScanWorker(
            [t.path for t in targets], recursive=False, auto_align=False
        )
        self.revert_scan_worker.finishedScan.connect(self._on_revert_scan_finished)
        self.revert_scan_worker.failed.connect(
            lambda msg: self._append_log("ERROR", f"重读原始标签失败：{msg}")
        )
        self.revert_scan_worker.start()

    def _on_revert_scan_finished(self, fresh: list[Track]) -> None:
        """把重读结果写回原 Track 对象（保持列表行位置不变）。"""
        by_path: dict[str, Track] = {}
        ambiguous: set[str] = set()
        for track in fresh:
            key = str(track.path).lower()
            if key in by_path:
                # 多轨 CUE 展开后同一文件有多条，不能简单按路径合并
                ambiguous.add(key)
            else:
                by_path[key] = track
        updated = 0
        for old in self._revert_targets:
            key = str(old.path).lower()
            new = by_path.get(key)
            if new is None or key in ambiguous:
                continue
            old.original = new.original
            old.working = new.working
            old.info = new.info
            old.notes = list(new.notes)
            old.status = new.status
            old.cue = new.cue
            old.cue_track = new.cue_track
            old.auto_aligned = False
            self.model.refresh_row(old)
            updated += 1
        self._revert_targets = []
        self._refresh_stats()
        self.brand_bar.set_status("就绪", theme.FG_DIM)
        self.status_hint.setText(
            i18n.tr_format("已恢复 {updated} 个文件的原始标签", updated=updated)
        )
        self._append_log(
            "INFO", f"已重新读取 {updated} 个文件，显示未对齐的原始标签"
        )

    # ------------------------------------------------------------ 拖拽

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        """拖入：只接受带 URL 的拖拽（文件/文件夹），其余交给基类忽略。

        不接受就返回，不调 ``acceptProposedAction`` —— Qt 靠这个决定光标显示成
        「可放置」还是「禁止」，误接受文本拖拽会出现拖一段文字进来却提示可导入。
        """
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        """放下：把本地文件与目录路径交给扫描线程。

        只取 ``isLocalFile()`` 的 URL，网络位置（http/ftp/UNC 未挂载）一律丢弃：
        ``Path`` 与后续的 mutagen 都处理不了这类地址，强行导入只会在扫描阶段
        抛出一堆无法解释的错误。
        """
        paths = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            self._start_scan(paths)
            event.acceptProposedAction()

    # ------------------------------------------------------------ 批处理

    def run_auto(self) -> None:
        """一键全自动：联网匹配 + 去水印 + 写标签 + 取歌词 + 重命名 + 文件夹封面。

        每个 ``BatchOptions`` 字段都直接映射到设置面板里对应的开关，而不是在这里
        另定一套策略 —— 用户在面板上关掉「自动重命名」，这里就必须不重命名，
        两处各写一份迟早会不一致。

        ``match_online`` 要求「联网总开关开」且「非离线模式」，两个条件分别对应
        设置面板上的不同控件，缺一个都会让用户觉得「我明明关了联网它还在访问网络」。
        """
        if not self._ensure_ready():
            return
        self._start_worker(
            BatchOptions(
                match_online=self.settings.online_enabled and not self.settings.offline_mode,
                clean_watermark=self.settings.watermark_enabled,
                write_tags=True,
                fetch_lyrics=self.settings.use_lrclib or self.settings.use_local_lyrics,
                do_rename=self.settings.rename_enabled,
                ensure_covers=self.settings.ensure_folder_cover,
            )
        )

    def run_local_only(self) -> None:
        """仅本地处理：不联网匹配，但保留本地歌词读取与写标签。

        ``fetch_lyrics=True`` 是刻意保留的：同目录下的 ``.lrc`` 与内嵌歌词不需要
        网络，用户选「仅本地」通常是不信任在线元数据，不是不想要本地已有的歌词。
        """
        if not self._ensure_ready():
            return
        self._start_worker(
            BatchOptions(
                match_online=False,
                clean_watermark=self.settings.watermark_enabled,
                write_tags=True,
                fetch_lyrics=True,
                do_rename=self.settings.rename_enabled,
                ensure_covers=self.settings.ensure_folder_cover,
            )
        )

    def confirm_save_all(self) -> None:
        """全部确认保存：把列表里所有未写入的标签变更确认并落盘（二次确认）。"""
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "请稍候", "已有任务在运行中。")
            return
        tracks = self.model.tracks()
        if not tracks:
            QMessageBox.information(self, "没有曲目", "请先添加音频文件。")
            return

        changed = [t for t in tracks if self._has_pending_changes(t)]
        if not changed:
            QMessageBox.information(self, "无需保存", "列表中没有待写入的标签变更。")
            return

        # 二次确认：写磁盘是重要操作
        reply = QMessageBox.question(
            self,
            "确认保存",
            f"将把 {len(changed)} 首曲目的标签变更写入磁盘（列表共 {len(tracks)} 首）。\n\n"
            "写入会修改音频文件的标签区块（有备份保护），确认继续吗？",
        )
        if reply != QMessageBox.Yes:
            return

        self._start_worker(
            BatchOptions(
                match_online=False,
                clean_watermark=False,
                write_tags=True,
                fetch_lyrics=False,
                do_rename=False,
                ensure_covers=False,
                write_only=True,
            )
        )

    @staticmethod
    def _has_pending_changes(track: Track) -> bool:
        """判断曲目是否有未写入的变更（working 相对 original）。"""
        fields = list(Tags.TEXT_FIELDS) + ["comment", "lyrics"]
        if any(track.working.get(f) != track.original.get(f) for f in fields):
            return True
        return track.working.cover != track.original.cover

    def _ensure_ready(self) -> bool:
        """批处理前置检查：没有并发任务在跑，且列表非空。

        两个条件都直接弹窗说明原因，而不是让按钮变灰 —— 手工处理时按钮是常亮的，
        点了没反应比弹一句「已有任务在运行」更让人困惑。
        """
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "请稍候", "已有任务在运行中。")
            return False
        if not self.model.tracks():
            QMessageBox.information(self, "没有曲目", "请先添加音频文件或文件夹。")
            return False
        return True

    def _start_worker(
        self, options: BatchOptions, tracks: Optional[list[Track]] = None
    ) -> None:
        """启动批处理线程，并把面板参数先落地。

        开头三步 ``apply_to`` → ``save`` → ``mark_saved`` 不能省：面板上的修改默认
        只标记「未保存」，若这里不先收进 ``settings``，线程读到的就是上一次保存的
        旧配置 —— 表现为「我改了模板但它还是按老名字重命名」。

        ``trackUpdated`` 连了两次：一次刷该行显示，一次刷统计卡。两个消费者各自
        独立，合到一个槽里以后任一方出错会连累另一方。

        ``tracks`` 参数允许只处理选中项，缺省才取全表。
        """
        self.settings_panel.apply_to(self.settings)
        self.settings.save()
        self.settings_panel.mark_saved()

        targets = tracks if tracks is not None else self.model.tracks()
        self._set_running(True)
        self.progress.setMaximum(len(targets))
        self.progress.setValue(0)
        if options.write_only:
            self.mode_label.setText(i18n.tr_text("确认保存"))
            self._append_log("INFO", f"开始写入 {len(targets)} 首的标签变更")
        else:
            self.mode_label.setText(
                i18n.tr_text("联网模式" if options.match_online else "离线模式")
            )
            self._append_log(
                "INFO",
                f"开始处理 {len(targets)} 首（"
                f"{i18n.tr_text('联网匹配' if options.match_online else '仅本地')}，"
                f"覆盖策略：{i18n.tr_text(self.settings.conflict())}）",
            )

        self.worker = ProcessorWorker(self.settings, targets, options)
        self.worker.trackUpdated.connect(self.model.refresh_row)
        self.worker.trackUpdated.connect(lambda _: self._refresh_stats())
        self.worker.progressChanged.connect(self._on_progress)
        self.worker.writeProgress.connect(self._on_write_progress)
        self.worker.coverProgress.connect(self._on_cover_progress)
        self.worker.coverSummary.connect(self._on_cover_summary)
        self.worker.phaseChanged.connect(self._on_phase)
        self.worker.finishedRun.connect(self._on_finished)
        self.worker.start()

    def _set_running(self, running: bool) -> None:
        """统一切换「有任务在跑」时的按钮与状态灯。

        批处理互斥只禁止**新的起播**、不停正在播的曲目：用户按下「一键全自动」
        不等于想把音乐静音，暂停属于过度打断（TC-GUI-22）。

        六个按钮一起动是因为它们都会启动新的重任务，任何漏掉的一个都能违反
        「同时只有一个 worker」这个前提。
        """
        self.progress.setVisible(running)
        self.btn_auto.setEnabled(not running)
        self.btn_save_all.setEnabled(not running)
        self.btn_local.setEnabled(not running)
        self.btn_auth.setEnabled(not running)
        self.btn_dedup.setEnabled(not running)
        self.btn_clear.setEnabled(not running)
        self.btn_stop.setEnabled(running)
        self.brand_bar.set_status(
            "处理中" if running else "就绪", theme.PURPLE if running else theme.FG_DIM
        )
        # 批处理互斥（TC-GUI-22）：只禁止**新的起播**，正在播的曲目继续播。
        # 暂停它属于过度打断 —— 用户按下「一键全自动」不等于想静音。
        if getattr(self, "player_bridge", None) is not None:
            self.player_bridge.set_busy(bool(running))
        if getattr(self, "player_bar", None) is not None:
            self.player_bar.set_playback_enabled(not running)
        if running:
            self._append_log("INFO", "批处理进行中：期间不能开始新的播放（当前曲目继续）")

    def stop(self) -> None:
        """停止当前所有可取消的后台任务（批处理、鉴定、封面、分轨、扫描）。"""
        stopped: list[str] = []
        if self.worker is not None and self.worker.isRunning():
            self.worker.cancel()
            stopped.append("批处理")
        if self.auth_worker is not None and self.auth_worker.isRunning():
            self.auth_worker.cancel()
            self._auth_stopped = True
            stopped.append("无损鉴定")
        if self.cover_worker is not None and self.cover_worker.isRunning():
            self.cover_worker.cancel()
            stopped.append("文件夹封面")
        if self.dedup_worker is not None and self.dedup_worker.isRunning():
            self.dedup_worker.cancel()
            self._dedup_stopped = True
            stopped.append("一键去重")
        if self.split_worker is not None and self.split_worker.isRunning():
            self.split_worker.cancel()
            self._split_stopped = True
            stopped.append("分轨导出")
        if self.scan_worker is not None and self.scan_worker.isRunning():
            self.scan_worker.cancel()
            stopped.append("扫描")
        if (
            self.revert_scan_worker is not None
            and self.revert_scan_worker.isRunning()
        ):
            self.revert_scan_worker.cancel()
            stopped.append("重读标签")

        if not stopped:
            self._append_log("INFO", "当前没有正在运行的任务")
            return
        self.btn_stop.setEnabled(False)
        self.status_hint.setText(i18n.tr_text("正在停止…"))
        self._append_log(
            "WARNING",
            i18n.tr_format(
                "已请求停止：{tasks}；当前文件结束后退出",
                tasks=(
                    "、".join(i18n.tr_text(name) for name in stopped)
                    if i18n.current() in ("zh_CN", "zh_TW")
                    else ", ".join(i18n.tr_text(name) for name in stopped)
                ),
            ),
        )

    def _on_progress(self, index: int, total: int) -> None:
        """批处理总进度（按曲目数计）。

        ``setMaximum(max(1, total))``：``total`` 为 0 时 Qt 会把进度条切成
        indeterminate 的来回跑马灯，看起来像卡死。
        """
        self.progress.setMaximum(max(1, total))
        self.progress.setValue(index)
        self.status_hint.setText(
            i18n.tr_format("处理中 {index} / {total}", index=index, total=total)
        )

    def _on_write_progress(self, index: int, total: int) -> None:
        """写盘阶段进度，与匹配阶段分开显示。

        写标签比联网匹配慢得多，两个阶段共用一个进度条会让用户长时间停在
        「90%」不动，误以为程序挂了。这里让写盘重新从 0 走到 100。
        """
        self.progress.setMaximum(max(1, total))
        self.progress.setValue(index)
        self.status_hint.setText(
            i18n.tr_format("写入标签 {index} / {total}", index=index, total=total)
        )

    def _on_cover_progress(self, index: int, total: int) -> None:
        """文件夹封面生成进度（按待处理的文件夹数计）。"""
        self.progress.setMaximum(max(1, total))
        self.progress.setValue(index)
        self.status_hint.setText(
            i18n.tr_format("生成文件夹封面 {index} / {total}", index=index, total=total)
        )

    def _on_cover_summary(self, summary) -> None:
        """封面汇总文案，写完就只留在状态栏，不追加日志。

        用 ``hasattr`` 兜底：汇总对象在正常路径上一定带 ``text()``，但测试里可能
        传字符串进来，直接调用会抛 AttributeError 把整个信号链弄断。
        """
        text = i18n.tr_text(summary.text()) if hasattr(summary, "text") else ""
        self.status_hint.setText(text)

    def _on_phase(self, name: str) -> None:
        """阶段切换：更新状态灯文字并把进度归零。

        必须归零。不同阶段的 ``total`` 含义完全不同（匹配按曲目、写盘按字段批次、
        封面按文件夹），不归零就会出现「刚进入封面上传却已经满格」的错觉。
        """
        self.brand_bar.set_status(i18n.tr_text(name), theme.CYAN)
        self.progress.setValue(0)

    def _on_finished(self, summary) -> None:
        """批处理结束：复位按钮、整体刷新、清空模式标签。

        ``refresh_all`` 而不是逐行刷新：批处理会改动曲目顺序之外的隐藏字段
        （状态、变更列表、备注），逐行容易漏，全刷一次最省心也最快。

        ``mode_label`` 是「联网模式 / 离线模式 / 确认保存」的临时标签，任务结束后
        必须清掉，否则下一任务开始前会一直挂着上一次的模式名。
        """
        self._set_running(False)
        self.model.refresh_all()
        self._refresh_stats()
        text = i18n.tr_text(summary.text()) if hasattr(summary, "text") else str(summary)
        self._append_log("INFO", text)
        self.status_hint.setText(text)
        self.mode_label.setText("")

    # ------------------------------------------------------------ 行操作

    def _selected_rows(self) -> list[int]:
        """选中行的**源模型**行号列表。

        必须 ``mapToSource``：表格显示的是代理模型的行号，中间隔着排序与筛选，
        拿视图行号去索引 model 会操作到完全不相干的行。
        """
        return [
            self.proxy.mapToSource(index).row()
            for index in self.table.selectionModel().selectedRows()
        ]

    def _selected_tracks(self) -> list[Track]:
        """选中的 Track 对象列表（跳过取不到的空位）。"""
        return [t for t in (self.model.track_at(r) for r in self._selected_rows()) if t]

    def remove_selected(self) -> None:
        """从列表移除选中项（不动磁盘文件），移除前二次确认。

        确认文案特意点明「会丢失匹配与编辑状态」：这些状态只存在内存里，移除后
        没有撤销路径，用户需要知道代价而不只是「不移除文件」。

        移除的集合里包含正在播放的曲目时必须先停播：否则旧曲继续放、而队列里
        已经没有它的位置，切歌逻辑会在不存在的行上打转。
        """
        rows = self._selected_rows()
        if not rows:
            return
        if QMessageBox.question(
            self,
            "移除选中项",
            f"从列表移除 {len(rows)} 项？（不删除磁盘文件，但会丢失这些项的匹配/编辑状态，需重新导入）",
        ) != QMessageBox.Yes:
            return
        # 移除的是正在播放的曲目时：先停播清状态，否则旧曲继续放且队列错位
        playing_row = self.model.playing_row()
        if playing_row in rows:
            self._force_stop_player()
        self.model.remove_rows(rows)
        self._refresh_stats()

    def delete_selected_from_disk(self) -> None:
        """把选中的音频文件移入系统回收站（可还原）。

        与「从列表移除」的本质区别：这里删的是磁盘文件。安全边界——
        走 Windows 回收站而不是直接删；正在播放的文件拒绝删除（PortAudio
        还握着句柄，删了播放立刻炸且不可恢复）。
        """
        from ..core.quarantine import send_to_recycle_bin

        tracks = self._selected_tracks()
        if not tracks:
            self._append_log("WARNING", "请先在列表中选中要删除的曲目")
            return
        # 正在播的必须拦下：文件被播放器占用时回收站操作也会失败
        playing_path = ""
        try:
            snap = self.player_bridge.last_snapshot() or {}
            playing_path = str((snap.get("track") or {}).get("path") or "")
        except Exception:  # noqa: BLE001
            pass
        deletable, blocked = [], []
        for t in tracks:
            if playing_path and t.path == Path(playing_path):
                blocked.append(t)
            else:
                deletable.append(t)
        if blocked:
            # v1.6.1 用户反馈：删除播放中的歌曲 → 立即停止播放后允许删除，
            # 不再跳过（旧行为会让人以为按钮坏了）
            self._force_stop_player()
            deletable.extend(blocked)
            self._append_log(
                "INFO",
                i18n.tr_format(
                    "{count} 首正在播放，已停止播放后一并删除", count=len(blocked)
                ),
            )
        if not deletable:
            return
        preview = "、".join(t.path.name for t in deletable[:5])
        more = f" 等 {len(deletable)} 个文件" if len(deletable) > 5 else ""
        if (
            QMessageBox.question(
                self,
                "删除选中曲目",
                f"把 {preview}{more} 移入系统回收站？\n\n（可从回收站还原；标签/播放记录不受影响）",
            )
            != QMessageBox.Yes
        ):
            return
        count, message = send_to_recycle_bin([t.path for t in deletable])
        if count > 0:
            rows = self._row_of_tracks(deletable[:count] if count <= len(deletable) else deletable)
            # 回收站可能只收下一部分；逐个探测还存在的文件再移出表格
            removed = [t for t in deletable if not t.path.exists()]
            self.model.remove_rows(self._row_of_tracks(removed))
            self._refresh_stats()
            self._append_log("INFO", f"已删除 {count} 个文件（{message}）")
        else:
            self._append_log("ERROR", f"删除失败：{message}")

    def _row_of_tracks(self, tracks: list[Track]) -> list[int]:
        """把 Track 对象列表换算成 model 行号列表。

        按 ``id()`` 而不是按 ``path`` 匹配：CUE 分轨展开后多条 Track 共享同一个
        文件路径，按路径换算会把它们全部命中同一行。
        """
        keys = {id(t) for t in tracks}
        return [i for i, t in enumerate(self.model.tracks()) if id(t) in keys]

    def open_playlists(self) -> None:
        """打开播放列表管理器（保存当前列表 / 载入 / 重命名 / 删除 / 排序）。"""
        paths = [str(track.path) for track in self.model.tracks()]
        dialog = PlaylistDialog(self.playlists, paths, self)
        dialog.loadRequested.connect(self._load_playlist)
        dialog.exec()

    def _load_playlist(self, paths: list[str], append: bool) -> None:
        """载入播放列表：跳过已丢失的文件，按需替换或追加到当前列表。

        缺失文件先过滤再判断「是否为空」：列表里 200 首丢了 199 首时仍然应该继续，
        只要还剩能载入的；全丢才提示，否则用户会以为整个列表都坏了。

        ``append=False`` 且当前列表非空时先确认再停播清空 —— 替换是不可撤销的，
        且清空列表等于队列没了，不停播会让旧曲继续放。
        """
        existing = [Path(p) for p in paths if Path(p).exists()]
        missing = len(paths) - len(existing)
        if missing:
            self._append_log("WARNING", f"播放列表里有 {missing} 个文件已不存在，已跳过")
        if not existing:
            QMessageBox.information(self, "播放列表", "这个列表里的文件都不在了。")
            return
        if not append and self.model.tracks():
            reply = QMessageBox.question(
                self, "载入播放列表",
                f"载入会替换当前列表（{len(self.model.tracks())} 首）并停止播放，继续吗？",
            )
            if reply != QMessageBox.Yes:
                return
            self._force_stop_player()
            self.model.clear()
            self._refresh_stats()
        self._start_scan(existing)
        self._append_log(
            "INFO",
            f"{'追加' if append else '载入'}播放列表：{len(existing)} 首"
            + (f"，跳过缺失 {missing} 个" if missing else ""),
        )

    def clear_all(self) -> None:
        """清空当前列表（不删磁盘文件），清空前后都保持播放状态自洽。

        列表被清空意味着队列也没了，必须先停播清状态：留着旧曲播放会让
        「列表空空但声音还在响」，且切歌时索引越界。
        """
        if not self.model.tracks():
            return
        if QMessageBox.question(self, "确认", "清空当前列表？（不会删除磁盘文件）") == QMessageBox.Yes:
            # 列表被清空 = 队列没了：必须立刻停播清状态，否则旧曲继续放
            self._force_stop_player()
            self.model.clear()
            self._refresh_stats()

    def edit_selected(self) -> None:
        """编辑标签：单选弹对话框，多选转批量编辑。

        多选时直接转 ``batch_edit_selected`` 而不是把首首串成连环弹窗 —— 选 50 首
        要点 50 次确认，是典型的「功能有但没法用」。

        ``changed_fields`` 用白名单枚举而不是遍历所有键：``Tags`` 里混着位深、
        时长这类只读派生字段，全量比对会把它们记成「用户改动」，写盘时白写一遍。
        """
        tracks = self._selected_tracks()
        if not tracks:
            return
        # 多选走批量编辑：每个字段打勾才修改，未勾选保持原值
        if len(tracks) > 1:
            self.batch_edit_selected()
            return
        track = tracks[0]
        dialog = TagEditDialog(track, self)
        if dialog.exec() == TagEditDialog.Accepted:
            self._push_tag_undo(tracks)
            track.working = dialog.result_tags()
            track.status = TrackStatus.PENDING
            track.changed_fields = [
                f
                for f in (
                    "title", "artist", "album", "albumartist", "date", "genre",
                    "track", "disc", "comment", "lyrics",
                )
                if track.working.get(f) != track.original.get(f)
            ]
            if track.working.cover != track.original.cover:
                track.changed_fields.append("cover")
            track.note("已手动编辑，等待写入")
            self.model.refresh_row(track)
            if getattr(self, "inspector", None) is not None:
                self.inspector.refresh()

    def _push_tag_undo(self, tracks: list[Track]) -> None:
        """记录写盘前的标签快照，支持 Ctrl+Z 撤销（最多 30 步）。"""
        self._undo_stack.append((list(tracks), [t.working.copy() for t in tracks]))
        if len(self._undo_stack) > 30:
            self._undo_stack.pop(0)

    def undo_last_tag_edit(self) -> None:
        """撤销上一次标签编辑（内存级，最多 30 步）。

        撤销后调 ``Processor._rebuild_changed_fields`` 复用管道里的差异计算，
        不在这里手写一套：两处各写一份规则必然漂移，会出现「撤销后仍然显示
        已修改」或「撤销后漏写了本该保留的变更」。
        """
        if not self._undo_stack:
            QMessageBox.information(self, "没有可撤销的操作", "当前没有可撤销的标签编辑。")
            return
        tracks, snapshots = self._undo_stack.pop()
        from ..pipeline.processor import Processor

        for track, snapshot in zip(tracks, snapshots):
            track.working = snapshot
            track.status = TrackStatus.PENDING
            track.notes = [n for n in track.notes if n != "已手动编辑，等待写入"]
            Processor._rebuild_changed_fields(track)
            self.model.refresh_row(track)
        self._refresh_stats()
        if getattr(self, "inspector", None) is not None:
            self.inspector.refresh()
        self._append_log("INFO", f"已撤销 {len(tracks)} 首的标签编辑")
        self.status_hint.setText(
            i18n.tr_format("已撤销 {count} 首的标签编辑", count=len(tracks))
        )

    def batch_edit_selected(self) -> None:
        """批量编辑选中曲目的标签：只有勾选的字段才会被修改（V1.1）。"""
        tracks = self._selected_tracks()
        if not tracks:
            return
        dialog = BatchTagEditDialog(tracks, self)
        if dialog.exec() != BatchTagEditDialog.Accepted:
            return

        values = dialog.result_values()
        if not values:
            QMessageBox.information(self, "未选择字段", "请至少勾选一个要修改的字段。")
            return

        self._push_tag_undo(tracks)
        changed_count = self._apply_batch_values(tracks, values)
        self._refresh_stats()
        if getattr(self, "inspector", None) is not None:
            self.inspector.refresh()
        self._append_log(
            "INFO",
            f"批量编辑 {len(tracks)} 首，实际变更 {changed_count} 首"
            f"（字段：{'、'.join(values)}）",
        )

    def _apply_batch_values(self, tracks: list[Track], values: dict[str, str]) -> int:
        """把批量编辑结果写入曲目的 working 标签，返回实际变更的曲目数。

        只处理 ``values`` 里出现的字段（即用户勾选的），其余字段保持原值。
        """
        changed_count = 0
        for track in tracks:
            touched = False
            for key, value in values.items():
                if track.working.get(key) != value:
                    track.working.set(key, value)
                    touched = True
                if key not in track.changed_fields:
                    track.changed_fields.append(key)
            if touched:
                track.status = TrackStatus.PENDING
                track.note(f"批量编辑：{'、'.join(values)}")
                changed_count += 1
            self.model.refresh_row(track)
        return changed_count

    def show_candidates(self) -> None:
        """为选中的第一首曲目检索候选匹配，结果弹选择框。

        worker 必须存进 ``self._match_workers``：PySide6 的 QObject 一旦没有 Python
        侧引用就会被回收，信号随之失效，表现是「点了检索一直没有反应」。
        ``finished`` 里再把它摘掉，避免列表无限增长。
        """
        tracks = self._selected_tracks()
        if not tracks:
            return
        track = tracks[0]
        self._append_log("INFO", f"正在检索候选：{track.path.name}")
        worker = MatchPreviewWorker(self.settings, track)
        worker.finishedMatch.connect(self._on_candidates)
        worker.failedMatch.connect(
            lambda _t, msg: self._append_log("ERROR", f"检索失败：{msg}")
        )
        self._match_workers.append(worker)
        worker.finished.connect(
            lambda: self._match_workers.remove(worker) if worker in self._match_workers else None
        )
        worker.start()

    def _on_candidates(self, track: Track, result) -> None:
        """候选检索完成：用户选定后按覆盖策略合并进 working 标签。

        ``merge`` 传 ``settings.conflict()`` 而不是硬编码覆盖：用户在设置里选了
        「只填空」，手动选定候选也必须遵守，否则「只填空」形同虚设。
        """
        if not result.candidates:
            QMessageBox.information(self, "无结果", "未找到候选，请检查歌名/歌手或网络连接。")
            return
        dialog = CandidateDialog(track, result.candidates, self)
        if dialog.exec() == CandidateDialog.Accepted and dialog.selected:
            chosen = dialog.selected
            changed = track.working.merge(chosen.to_tags(), self.settings.conflict())
            track.confidence = chosen.confidence
            track.source = chosen.source
            track.status = TrackStatus.MATCHED
            track.changed_fields.extend(c for c in changed if c not in track.changed_fields)
            track.note(f"手动选定：{chosen.label}（{chosen.confidence:.0%}）")
            self.model.refresh_row(track)
            self._append_log("INFO", f"{track.path.name} 已选定候选：{chosen.label}")

    def confirm_selected(self) -> None:
        """一键确认「待人工确认」曲目：检索后直接采纳最高分候选，无需逐个弹窗。"""
        tracks = [
            t for t in self._selected_tracks()
            if t.status is TrackStatus.NEEDS_REVIEW
        ]
        if not tracks:
            QMessageBox.information(
                self, "无需确认",
                "请先选中「待人工确认」状态的曲目（匹配置信度低于阈值的那批）。",
            )
            return
        self._append_log("INFO", f"开始确认 {len(tracks)} 首（采纳最高分候选）")
        for track in tracks:
            worker = MatchPreviewWorker(self.settings, track)
            worker.finishedMatch.connect(self._on_confirm)
            worker.failedMatch.connect(
                lambda t, msg: self._append_log("ERROR", f"确认失败 {t.path.name}：{msg}")
            )
            self._match_workers.append(worker)
            worker.finished.connect(
                lambda w=worker: self._match_workers.remove(w) if w in self._match_workers else None
            )
            worker.start()

    def _on_confirm(self, track: Track, result) -> None:
        """一键确认：直接采纳最高分候选。

        取 ``candidates[0]`` 是安全的 —— core 层返回时已按分数降序排好，
        这里再排一次只会引入两处排序口径不一致的风险。
        """
        if not result.candidates:
            track.note("无可采纳的候选，请手动编辑标签")
            self.model.refresh_row(track)
            self._append_log("WARNING", f"{track.path.name} 未找到可确认的候选")
            return
        chosen = result.candidates[0]
        changed = track.working.merge(chosen.to_tags(), self.settings.conflict())
        track.confidence = chosen.confidence
        track.source = chosen.source
        track.status = TrackStatus.MATCHED
        track.changed_fields.extend(c for c in changed if c not in track.changed_fields)
        track.note(f"已确认：{chosen.label}（{chosen.confidence:.0%}）")
        self.model.refresh_row(track)
        self._refresh_stats()
        self._append_log("INFO", f"{track.path.name} 已确认采纳：{chosen.label}")

    def open_folder(self) -> None:
        """在资源管理器中打开选中曲目所在目录（仅 Windows 有效）。"""
        tracks = self._selected_tracks()
        if not tracks:
            return
        import os

        try:
            os.startfile(str(tracks[0].path.parent))  # type: ignore[attr-defined]
        except OSError as exc:
            self._append_log("ERROR", f"打开目录失败：{exc}")

    def copy_path(self) -> None:
        """复制首个选中曲目的完整路径到剪贴板。"""
        tracks = self._selected_tracks()
        if not tracks:
            return
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText(str(tracks[0].path))
        self.status_hint.setText(
            i18n.tr_format("已复制路径：{name}", name=tracks[0].path.name)
        )

    def revert_selected(self) -> None:
        """撤销本地修改：把 working 还原成 original，清空匹配痕迹。

        ``confidence`` / ``source`` / ``notes`` 一并清掉：只还原标签而留着「已匹配
        99%」的标记，界面会显示一个已经不存在了的匹配结论。
        """
        for track in self._selected_tracks():
            track.reset_working()
            track.status = TrackStatus.PENDING
            track.confidence = 0.0
            track.source = ""
            track.notes.clear()
            self.model.refresh_row(track)
        self._refresh_stats()

    def _header_menu(self, pos) -> None:
        """表头右键菜单：逐列勾选显隐。

        菜单每次重建、不缓存：列名走 i18n，缓存下来的 action 文本在切换语言后
        仍然是旧语言，菜单里会出现中英混排。
        """
        from PySide6.QtWidgets import QMenu

        menu = QMenu(self)
        for index, (label, _, _) in enumerate(COLUMNS):
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(not self.table.isColumnHidden(index))
            action.toggled.connect(
                lambda checked, i=index: self.table.setColumnHidden(i, not checked)
            )
        menu.exec(self.table.horizontalHeader().mapToGlobal(pos))

    def _show_context_menu(self, pos) -> None:
        """列表右键菜单：播放入口 + 编辑 + 鉴定清理 + 文件操作，按危险度分组。

        右键的行若不在当前选中集合里，先清掉旧多选并选中它 —— 否则「移入隔离区」
        「删除歌曲」拿到的 ``_selected_tracks()`` 是上一次选中的行，与用户右键点的
        那一行对不上，表现出来就是「点了没反应」，而实际动的是别的文件。
        """
        index = self.table.indexAt(pos)
        if not index.isValid():
            return
        from PySide6.QtWidgets import QMenu

        # 修复：右键点击的行若不在当前选中集合里，先选中它（并清掉旧多选）。
        # 否则「移入隔离区 / 删除歌曲」等操作拿到的 _selected_tracks() 是
        # 之前选中的行，跟用户右键点的那一行对不上，表现就是「点了没反应」。
        selected = self.table.selectionModel().selectedRows()
        if index not in selected:
            self.table.selectionModel().select(
                index,
                QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows,
            )
            self.table.setCurrentIndex(index)

        menu = QMenu(self)
        # 置顶的播放四项（架构 6.2：播放入口只在播放条与右键菜单）
        menu.addAction(i18n.tr_text("播放"), self.play_current_row)
        menu.addAction(
            i18n.tr_text("下一首播"), lambda: self.add_selected_to_queue(play_next=True)
        )
        menu.addAction(
            i18n.tr_text("稍后播放"), lambda: self.add_selected_to_queue(play_next=False)
        )
        menu.addAction(
            i18n.tr_text("加入队列"), lambda: self.add_selected_to_queue(play_next=False)
        )
        menu.addAction(
            i18n.tr_text("定位到正在播放") + "\tCtrl+Shift+P", self._locate_playing
        )
        menu.addSeparator()
        menu.addAction(i18n.tr_text("编辑标签") + "\tCtrl+E", self.edit_selected)
        menu.addAction(i18n.tr_text("批量编辑标签…"), self.batch_edit_selected)
        menu.addAction(i18n.tr_text("查看候选匹配"), self.show_candidates)
        menu.addAction(i18n.tr_text("确认匹配（采纳最佳候选）"), self.confirm_selected)
        menu.addAction(i18n.tr_text("撤销标签编辑"), self.undo_last_tag_edit)
        menu.addAction(i18n.tr_text("撤销本地修改"), self.revert_selected)
        menu.addSeparator()
        menu.addAction(i18n.tr_text("查看频谱"), self.show_spectrum)
        menu.addAction(i18n.tr_text("分轨导出（CUE / SACD ISO）…"), self.run_split_cue)
        menu.addAction(i18n.tr_text("移入隔离区"), self._quarantine_selected)
        menu.addAction(i18n.tr_text("删除歌曲…"), self.delete_selected)
        menu.addSeparator()
        menu.addAction(i18n.tr_text("打开所在文件夹"), self.open_folder)
        menu.addAction(i18n.tr_text("复制完整路径"), self.copy_path)
        menu.addSeparator()
        menu.addAction(i18n.tr_text("按标签重命名本目录…"), self.rename_folder)
        menu.addAction(i18n.tr_text("仅处理选中项"), self._run_selected)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _on_selection_changed(self, *_) -> None:
        """选择变化：把第一首推给详情面板。

        只取第一首是刻意的 —— 详情面板展示的是单曲信息，多选时逐首轮播反而
        看不清；批量操作的结果请看列表本身。
        """
        tracks = self._selected_tracks()
        self.inspector.set_track(tracks[0] if tracks else None)

    def _select_verdict_filter(self, key: str) -> None:
        """切换判定筛选胶囊（全部 / 真无损 / 假无损 / 可疑并集 / 无法判定）。

        ``setChecked`` 前后夹 ``blockSignals``：胶囊是 checkable 的，程序化设置
        同样会发 ``clicked``，不屏蔽就会形成「设置 → 回调 → 再设置」的递归。
        """
        chip = self.verdict_chips.get(key)
        if chip is None:
            return
        self._verdict_key = key
        chip.blockSignals(True)
        chip.setChecked(True)
        chip.blockSignals(False)
        self.proxy.set_verdict_group(key)

    def _quarantine_selected(self) -> None:
        """右键直接把选中项送进隔离区（不弹清单，仅对已鉴定的项生效）。"""
        from ..core.quarantine import QuarantineStore

        tracks = [t for t in self._selected_tracks() if t.path.exists()]
        _seen: set[str] = set()
        tracks = [t for t in tracks
                  if not (str(t.path).lower() in _seen or _seen.add(str(t.path).lower()))]
        if not tracks:
            return
        total = sum(t.path.stat().st_size for t in tracks)
        if QMessageBox.question(
            self,
            "移入隔离区",
            f"将 {len(tracks)} 个文件（{total / 1024 / 1024:.0f} MB）移入隔离区？\n"
            "可在「更多 → 隔离区管理」中还原。",
        ) != QMessageBox.Yes:
            return
        store = QuarantineStore()
        created, failed = store.move_in(
            [(t.path, t.authenticity.verdict if t.authenticity else "",
              t.authenticity.detail_text if t.authenticity else "") for t in tracks]
        )
        removed = [t for t in self.model.tracks() if not t.path.exists()]
        self.model.remove_tracks(removed)
        self._refresh_stats()
        self._append_log("WARNING", f"已隔离 {len(created)} 个文件，{len(failed)} 个失败")

    def delete_selected(self) -> None:
        """删除歌曲：把选中项的本地文件移入回收站或彻底删除（二次确认）。

        与「移入隔离区」的区别：隔离区是软件自己的暂存（记录判定依据），
        这里面向「用户就是不想再要这个文件」的场景，直接走系统回收站。
        """
        from ..core.quarantine import (
            QuarantineStore,
            delete_permanently,
            send_to_recycle_bin,
        )

        tracks = [t for t in self._selected_tracks() if t.path.exists()]
        # 分轨条目共享同一文件，按 path 去重避免对同一文件重复删除
        _seen: set[str] = set()
        tracks = [t for t in tracks
                  if not (str(t.path).lower() in _seen or _seen.add(str(t.path).lower()))]
        if not tracks:
            QMessageBox.information(self, "没有文件", "选中项没有可删除的本地文件。")
            return
        total = sum(t.path.stat().st_size for t in tracks)
        paths = [t.path for t in tracks]

        box = QMessageBox(self)
        box.setWindowTitle("删除歌曲")
        box.setIcon(QMessageBox.Warning)
        box.setText(
            f"将处理 {len(tracks)} 个音频文件（{total / 1024 / 1024:.0f} MB）。\n\n"
            "「移入回收站」可还原；「彻底删除」不可恢复，请谨慎。"
        )
        box.addButton("移入回收站", QMessageBox.AcceptRole)
        perm_btn = box.addButton("彻底删除", QMessageBox.DestructiveRole)
        cancel_btn = box.addButton("取消", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()

        if clicked is cancel_btn or clicked is None:
            return

        if clicked is perm_btn:
            # 彻底删除：不可恢复，再问一次
            if QMessageBox.question(
                self,
                "最后确认",
                f"确定要【彻底删除】{len(tracks)} 个文件吗？\n此操作不可恢复！",
            ) != QMessageBox.Yes:
                return
            done, failed = delete_permanently(paths)
            removed = [t for t in self.model.tracks() if not t.path.exists()]
            self._append_log(
                "WARNING",
                f"已彻底删除 {done} 个文件" + (f"，{len(failed)} 个失败" if failed else ""),
            )
            for path, reason in failed:
                self._append_log("ERROR", f"删除失败 {path.name}：{reason}")
        else:
            count, error = send_to_recycle_bin(paths)
            if count == 0:
                # 回收站不可用（非 Windows 或策略禁用），回退隔离区，绝不丢文件
                self._append_log("WARNING", f"回收站不可用（{error}），改用隔离区")
                store = QuarantineStore()
                created, failed = store.move_in([(t.path, "", "") for t in tracks])
                removed = [t for t in self.model.tracks() if not t.path.exists()]
                self._append_log("WARNING", f"已隔离 {len(created)} 个文件（可还原）")
            else:
                removed = [t for t in self.model.tracks() if not t.path.exists()]
                self._append_log("WARNING", f"已移入回收站 {count} 个文件（可在资源管理器还原）")

        if removed:
            self.model.remove_tracks(removed)
            self._refresh_stats()
        self.status_hint.setText(
            f"已删除 {len(removed)} 个文件" if removed else "删除未生效：文件仍存在，请检查权限"
        )

    def _strip_selected_numbers(self) -> None:
        """对选中曲目的标题做一次「去序号」，立即可见。"""
        from ..core.clean import strip_track_number

        tracks = self._selected_tracks() or self.model.tracks()
        count = 0
        for track in tracks:
            title = track.working.title
            if not title:
                continue
            new_title, stripped = strip_track_number(title)
            if stripped:
                track.working.title = new_title
                if "title" not in track.changed_fields:
                    track.changed_fields.append("title")
                track.note("去序号")
                self.model.refresh_row(track)
                count += 1
        self._append_log("INFO", f"已去除 {count} 个标题的序号前缀")
        self.status_hint.setText(
            i18n.tr_format("去序号：{count} 个标题已更新", count=count)
        )

    def _run_selected(self) -> None:
        """只处理当前选中的曲目（右键菜单里的局部批处理）。

        ``do_rename=False`` 是刻意的：重命名的一致性是按专辑整体成立的，
        局部处理几首会让同一张专辑出现两种命名风格，所以局部处理不改文件名。
        """
        tracks = self._selected_tracks()
        if not tracks:
            return
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "请稍候", "已有任务在运行中。")
            return
        self.settings_panel.apply_to(self.settings)
        self._set_running(True)
        self.progress.setMaximum(len(tracks))
        self.progress.setValue(0)
        self.worker = ProcessorWorker(
            self.settings,
            tracks,
            BatchOptions(
                match_online=self.settings.online_enabled and not self.settings.offline_mode,
                clean_watermark=self.settings.watermark_enabled,
                write_tags=True,
                fetch_lyrics=True,
                do_rename=False,
            ),
        )
        self.worker.trackUpdated.connect(self.model.refresh_row)
        self.worker.trackUpdated.connect(lambda _: self._refresh_stats())
        self.worker.progressChanged.connect(self._on_progress)
        self.worker.writeProgress.connect(self._on_write_progress)
        self.worker.phaseChanged.connect(self._on_phase)
        self.worker.finishedRun.connect(self._on_finished)
        self.worker.start()

    # ------------------------------------------------------------ 真假无损鉴定

    def run_authenticity(self) -> None:
        """真假无损鉴定：解码波形看频谱能量分布，判断是否被有损转码冒充无损。

        先查 ffmpeg 再动手：鉴定必须解码，缺组件时静默降级成「按标签猜」等于
        给出错误结论，宁可拦住并告诉用户怎么装。

        无选中项时退回「全部无损文件」而不是全表 —— 有损格式本来就没有「真假」
        可言，把 MP3 也塞进去只会拖慢速度并污染统计。

        按路径去重：CUE 分轨展开后同一整轨文件对应十几行，不去重会对同一个文件
        重复解码十几遍。
        """
        from ..core.authenticity import ffmpeg_available

        if not ffmpeg_available():
            QMessageBox.warning(
                self,
                "缺少解码组件",
                "真假无损鉴定需要 ffmpeg 解码音频。\n\n"
                "本机未找到 ffmpeg，请把 ffmpeg.exe 放到程序目录，"
                "或安装 imageio-ffmpeg 后重试。",
            )
            return
        if self.auth_worker is not None and self.auth_worker.isRunning():
            QMessageBox.information(self, "请稍候", "正在鉴定中，请等待完成。")
            return

        selected = self._selected_tracks()
        targets = selected or [
            t for t in self.model.tracks()
            if t.status is not TrackStatus.UNSUPPORTED and t.info.lossless
        ]
        # 分轨展开后同一整轨文件可能有多行，按 path 去重，避免对同一文件重复鉴定
        seen: set[str] = set()
        deduped = [t for t in targets if not (str(t.path).lower() in seen or seen.add(str(t.path).lower()))]
        targets = deduped
        if not targets:
            QMessageBox.information(
                self, "没有可鉴定的曲目",
                "无损鉴定只对有损/无损判断意义，请先添加 FLAC / APE / WAV / DSD 等文件。",
            )
            return

        self._set_running(True)
        self._auth_stopped = False
        self.progress.setMaximum(len(targets))
        self.progress.setValue(0)
        self.brand_bar.set_status("鉴定中", theme.CYAN)
        self._append_log(
            "INFO", f"开始无损鉴定 {len(targets)} 首（{'选中项' if selected else '全部无损文件'}）"
        )

        self.auth_worker = AuthenticityWorker(targets, workers=max(2, self.settings.concurrency))
        self.auth_worker.trackDone.connect(self._on_auth_track)
        self.auth_worker.progressChanged.connect(self._on_auth_progress)
        self.auth_worker.finishedAll.connect(self._on_auth_finished)
        self.auth_worker.failed.connect(lambda m: self._append_log("ERROR", f"鉴定失败：{m}"))
        self.auth_worker.start()

    def _on_auth_track(self, track: Track, result) -> None:
        # 同一整轨文件的多个分轨条目共享鉴定结果（按 path 同步）
        """单首鉴定完成：把结论同步给同路径的所有分轨行。

        同一整轨文件的多个分轨条目共享同一个音频流，鉴定结论必然相同，只更新
        被鉴定的那一行会让其余行永远停在「无法判定」。

        每判完一首就刷统计卡，让「假无损」数字随扫描实时上涨 —— 只在结束时
        刷一次会让长扫描全程没有反馈。
        """
        key = str(track.path).lower()
        for t in self.model.tracks():
            if str(t.path).lower() == key:
                t.authenticity = result
                self.model.refresh_row(t)
        # 每判完一首就刷新统计卡，让「假无损」数字随扫描实时上涨
        self._refresh_stats()
        if result.reasons:
            self._append_log(
                "WARNING" if result.is_suspicious else "INFO",
                i18n.tr_format(
                    "{name} → {verdict}（{detail}）",
                    name=track.path.name,
                    verdict=i18n.tr_verdict(result.verdict),
                    detail=i18n.tr_text(result.detail_text),
                ),
            )

    def _on_auth_progress(self, index: int, total: int) -> None:
        """鉴定进度（按曲目数计）。"""
        self.progress.setMaximum(max(1, total))
        self.progress.setValue(index)
        self.status_hint.setText(
            i18n.tr_format("鉴定中 {index} / {total}", index=index, total=total)
        )

    def _on_auth_finished(self, true_count: int, suspect: int, unknown: int) -> None:
        """鉴定全部结束：复位 UI、统一刷新、按是否中途停止给不同文案。

        ``_auth_stopped`` 分支必须区分：「已停止」与「已完成」都说成「鉴定完成」
        会让用户以为整库都扫过了，实际只扫了一半。

        有可疑项时自动勾「只看问题」是顺手帮用户把问题项筛出来，日志里写明
        去哪看，避免筛完了却不知道列表为什么变短。
        """
        self._set_running(False)
        self.brand_bar.set_status("就绪", theme.FG_DIM)
        self.model.refresh_all()
        # 扫描结束后统一刷新统计卡，把同批推定改判的结果也一并计入
        self._refresh_stats()
        if self._auth_stopped:
            msg = i18n.tr_format(
                "鉴定已停止：已完成真无损 {true}，可疑 {suspect}，无法判定 {unknown}",
                true=true_count,
                suspect=suspect,
                unknown=unknown,
            )
            self._append_log("WARNING", msg)
            self._auth_stopped = False
        else:
            msg = i18n.tr_format(
                "鉴定完成：真无损 {true}，可疑 {suspect}，无法判定 {unknown}",
                true=true_count,
                suspect=suspect,
                unknown=unknown,
            )
            self._append_log("WARNING" if suspect else "INFO", msg)
            if suspect:
                self._append_log("INFO", "已自动勾选「只看问题」，可从表格筛出可疑项")
        self.status_hint.setText(msg)

    # ------------------------------------------------------------ 清理假无损

    # ------------------------------------------------------------ 一键去重

    def run_dedup(self) -> None:
        """一键去重：扫描 → 审查对话框 → 可还原地清理。

        前置检查的三件事都是"做了会出事"的：曲库为空会扫出 0 组让用户以为功能
        坏了；别的 worker 在跑时清理会把正在读的文件移走（R11）；ffmpeg 缺失时
        必须**先说出来**再降级，不能静默只按标签判（AC-12）。
        """
        from ..core.dedup import DedupOptions

        tracks = self.model.tracks()
        if not tracks:
            QMessageBox.information(
                self, i18n.tr("dedup_no_tracks_title"), i18n.tr("dedup_no_tracks")
            )
            return
        running = [
            name for name, worker in (
                ("一键全自动", self.worker),
                ("真假鉴定", self.auth_worker),
                ("文件夹封面", self.cover_worker),
                ("分轨导出", self.split_worker),
                ("扫描", self.scan_worker),
            )
            if worker is not None and worker.isRunning()
        ]
        if running:
            QMessageBox.information(
                self,
                i18n.tr("dedup_busy_title"),
                i18n.tr_format("dedup_busy", tasks="、".join(running)),
            )
            return
        options = DedupOptions.from_settings(self.settings)
        if options.ffmpeg is None:
            # AC-12：必须显式告知降级，并给用户"继续（仅标签/文件名）"的选择
            reply = QMessageBox.warning(
                self,
                i18n.tr("dedup_need_ffmpeg"),
                i18n.tr("dedup_need_ffmpeg")
                + "\n\n"
                + i18n.tr("dedup_fallback_meta_only"),
                QMessageBox.Ok | QMessageBox.Cancel,
                QMessageBox.Ok,
            )
            if reply != QMessageBox.Ok:
                return

        # D0 的前置条件缺失时**只关掉这一档**、照常跑 D1/D2 —— 用户要的查重
        # 还是要出结果，只是少了最强那档。整批中止等于因为一个可选增强
        # 把主功能也废掉。
        if options.include_acoustid:
            from ..net import acoustid as acoustid_mod

            if not acoustid_mod.available():
                QMessageBox.information(
                    self, i18n.tr("dedup"), i18n.tr("dedup_acoustid_unavailable"))
                options.include_acoustid = False
                self._append_log("WARNING", i18n.tr("dedup_acoustid_unavailable"))
            elif not (self.settings.acoustid_key or "").strip():
                QMessageBox.information(
                    self, i18n.tr("dedup"), i18n.tr("dedup_acoustid_no_key"))
                options.include_acoustid = False
                self._append_log("WARNING", i18n.tr("dedup_acoustid_no_key"))

        self._dedup_stopped = False
        self.dedup_worker = DedupScanWorker(tracks, options, self, self.settings)
        self.dedup_worker.phaseChanged.connect(self._on_dedup_phase)
        self.dedup_worker.progressChanged.connect(self._on_dedup_progress)
        self.dedup_worker.finishedAll.connect(self._on_dedup_finished)
        self.dedup_worker.failed.connect(
            lambda message: self._append_log(
                "ERROR", i18n.tr_format("dedup_failed", message=message)
            )
        )
        self._append_log(
            "INFO",
            i18n.tr_format(
                "dedup_scan_started",
                count=len(tracks),
                degraded=(
                    i18n.tr("dedup_scan_started_degraded")
                    if options.ffmpeg is None
                    else ""
                ),
            ),
        )
        self.btn_dedup.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.progress.setVisible(True)
        self.progress.setMaximum(max(1, len(tracks)))
        self.progress.setValue(0)
        self.brand_bar.set_status(i18n.tr("dedup"), theme.CYAN)
        self.status_hint.setText(i18n.tr("dedup_phase_build"))
        self.dedup_worker.start()

    def _on_dedup_phase(self, text: str) -> None:
        """去重扫描阶段文案（建指纹 / 分组 / 收尾）。"""
        self.status_hint.setText(text)

    def _on_dedup_progress(self, done: int, total: int) -> None:
        """去重扫描进度，用 ``min`` 夹一次防止越界。

        ``done`` 由工作线程自增，与 UI 侧读到的 ``total`` 可能差一拍，
        直接 ``setValue`` 超出 range 在部分样式下会让进度条画到框外。
        """
        self.progress.setMaximum(max(1, total))
        self.progress.setValue(min(done, max(1, total)))

    def _on_dedup_finished(self, result: object) -> None:
        """扫描结束：复位 UI，然后（若还有结果）打开审查对话框。"""
        from .dedup import DedupDialog

        self.btn_dedup.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.progress.setVisible(False)
        self.brand_bar.set_status("就绪", theme.FG_DIM)
        self._dedup_stopped = False

        groups = list(getattr(result, "groups", []) or [])
        elapsed = float(getattr(result, "elapsed", 0.0) or 0.0)
        self._append_log(
            "INFO",
            i18n.tr_format(
                "dedup_scan_done",
                count=len(groups),
                scanned=int(getattr(result, "scanned", 0) or 0),
                elapsed=f"{elapsed:.1f} s",
            ),
        )
        if getattr(result, "cancelled", False):
            self._append_log("WARNING", i18n.tr("dedup_cancelled"))
        if not groups:
            self.status_hint.setText(
                i18n.tr_format("dedup_zero_groups", name=i18n.tr("dedup"))
            )
            # 取消后 0 组不能说「没有重复」—— 那是"还没扫完"，两种结论必须分开
            message = (
                i18n.tr("dedup_cancelled")
                if getattr(result, "cancelled", False)
                else i18n.tr("dedup_none_found")
            )
            QMessageBox.information(self, i18n.tr("dedup"), message)
            return

        dialog = DedupDialog(result, self.settings, self)
        if dialog.exec() != DedupDialog.Accepted:
            return
        self._apply_dedup_cleanup(dialog)

    def _apply_dedup_cleanup(self, dialog: object) -> None:
        """按对话框选择的处理方式清理，并写 CSV 清单。

        三条路径都复用 ``core.quarantine`` 的既有实现 —— 这里**不写**任何
        ``os.remove``：回收站不可用时必须回退隔离区（宁可多占磁盘，也不能让
        用户的文件凭空消失）。
        """
        from ..core.dedup import export_groups_csv
        from ..core.paths import log_dir
        from ..core.quarantine import (
            QuarantineStore,
            delete_permanently,
            human_size,
            send_to_recycle_bin,
        )
        import time as _time

        from .cleanup import MODE_DELETE, MODE_QUARANTINE

        groups = list(getattr(dialog, "groups", []) or [])
        mode = str(getattr(dialog, "mode", "recycle"))
        paths = list(getattr(dialog, "pending_paths", lambda: [])())

        # 纵深防御：对话框的 _on_accept 已经校验过一次，但这里再校一次。
        # 理由是「每组至少留一个」是删除用户的母带级操作的最后一道闸 ——
        # 一旦这条校验只存在于 UI 层，任何脚本化调用或被替换的 dialog 对象
        # 都能绕过它。validate_selection 是纯 core 函数，重复调用没有副作用。
        from ..core.dedup import validate_selection

        guard_errors = validate_selection(groups)
        if guard_errors:
            QMessageBox.warning(
                self,
                i18n.tr("dedup"),
                "\n".join(guard_errors) or i18n.tr("dedup_must_keep_one"),
            )
            self._append_log("ERROR", "去重清理被拦下：" + "；".join(guard_errors))
            return

        # 正在播放的文件先停播：PortAudio 握着句柄时移动/删除必然失败
        playing = self._playing_path()
        if playing and any(str(p).lower() == playing for p in paths):
            self._force_stop_player()
            self._append_log("INFO", i18n.tr("dedup_stop_playing"))

        freed = sum(p.stat().st_size for p in paths if p.exists())
        removed: list[Track] = []
        failed: list[tuple[Path, str]] = []
        if not paths:
            return

        if mode == MODE_DELETE:
            done, failed = delete_permanently(paths)
            self._append_log(
                "WARNING",
                i18n.tr_format("dedup_deleted_count", count=done)
                + (f"，{len(failed)} 个失败" if failed else ""),
            )
            removed = [t for t in self.model.tracks() if not t.path.exists()]
        elif mode == MODE_QUARANTINE:
            store = QuarantineStore()
            created, failed = store.move_in(
                [
                    (path, "重复文件", "一键去重 · 见导出清单")
                    for path in paths
                ]
            )
            removed = [t for t in self.model.tracks() if not t.path.exists()]
            self._append_log(
                "WARNING",
                i18n.tr_format("dedup_quarantined", count=len(created), path=store.root),
            )
        else:
            count, error = send_to_recycle_bin(paths)
            if count == 0:
                # 回收站不可用（非 Windows / 被策略禁用）→ 回退隔离区，绝不静默失败
                self._append_log(
                    "WARNING", i18n.tr_format("dedup_recycle_unavailable", error=error)
                )
                store = QuarantineStore()
                created, failed = store.move_in(
                    [(path, "重复文件", "一键去重 · 回收站不可用，已改隔离") for path in paths]
                )
                removed = [t for t in self.model.tracks() if not t.path.exists()]
                self._append_log(
                    "WARNING", i18n.tr_format("dedup_quarantined_fallback", count=len(created))
                )
            else:
                removed = [t for t in self.model.tracks() if not t.path.exists()]
                self._append_log(
                    "WARNING", i18n.tr_format("dedup_recycled", count=count)
                )

        for path, reason in failed:
            self._append_log(
                "ERROR",
                i18n.tr_format("清理失败 {name}：{message}", name=path.name, message=reason),
            )

        # 清单落盘：即使清理全部失败也要写，用户才知道"我判定过哪些"
        csv_path = None
        try:
            csv_path = export_groups_csv(
                groups, Path(log_dir()) / f"dedup-{_time.strftime('%Y%m%d-%H%M%S')}.csv"
            )
        except OSError as exc:
            self._append_log(
                "ERROR", i18n.tr_format("dedup_export_failed", message=str(exc))
            )

        if removed:
            self.model.remove_tracks(removed)
            self._refresh_stats()

        ok = sum(1 for path in paths if not path.exists())
        summary = i18n.tr_format(
            "dedup_result_summary",
            ok=ok,
            failed=len(failed),
            size=human_size(freed),
        )
        self._append_log("INFO", summary)
        self.status_hint.setText(summary)
        if csv_path is not None:
            self._append_log(
                "INFO", i18n.tr_format("dedup_summary_saved", path=csv_path)
            )
        box = QMessageBox(self)
        box.setWindowTitle(i18n.tr("dedup"))
        box.setText(summary)
        if csv_path is not None:
            box.setInformativeText(i18n.tr_format("dedup_summary_label", path=csv_path))
        open_button = box.addButton(i18n.tr("dedup_open_quarantine"), QMessageBox.ActionRole)
        export_button = box.addButton(i18n.tr("dedup_export"), QMessageBox.ActionRole)
        box.addButton(i18n.tr("msg_ok"), QMessageBox.AcceptRole)
        box.exec()
        if box.clickedButton() is open_button:
            self.open_quarantine()
        elif box.clickedButton() is export_button and csv_path is not None:
            # 报表路径可能含用户自定义的艺术家/专辑名，走参数列表调用，
            # 不要拼进 os.system 的命令行字符串（见 paths.reveal_in_explorer）
            from .core import paths as _paths

            if not _paths.reveal_in_explorer(csv_path):
                self._append_log(
                    "ERROR", i18n.tr_format("dedup_open_list_failed", message=str(csv_path))
                )

    def _playing_path(self) -> str:
        """当前正在播放的文件路径（小写）；未播放返回空串。

        清理前必须问一次：PortAudio 握着文件句柄时移动/删除会失败，而"删除失败"
        这种提示对用户毫无意义 —— 正确做法是先停播（与「删除选中」同一策略）。
        """
        try:
            snapshot = self.player_bridge.last_snapshot() or {}
            return str((snapshot.get("track") or {}).get("path") or "").lower()
        except Exception:  # noqa: BLE001 - 播放桥不可用时视为未播放
            return ""

    def run_cleanup(self) -> None:
        """一键清理：把判定为假无损/可疑的文件移出曲库。"""
        from ..core.authenticity import removable_tracks
        from ..core.quarantine import (
            QuarantineStore,
            delete_permanently,
            send_to_recycle_bin,
        )
        from .cleanup import MODE_DELETE, MODE_QUARANTINE, CleanupDialog

        if self.auth_worker is not None and self.auth_worker.isRunning():
            QMessageBox.information(self, "请稍候", "鉴定仍在进行中，请等它跑完再清理。")
            return
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "请稍候", "批处理正在运行，先停止再清理。")
            return

        scope = self._selected_tracks() or self.model.tracks()
        candidates = removable_tracks(
            scope, include_suspect=self.settings.cleanup_include_suspect
        )
        # 分轨条目共享同一整轨文件，删除/隔离只需对每个文件操作一次
        seen: set[str] = set()
        candidates = [t for t in candidates
                      if not (str(t.path).lower() in seen or seen.add(str(t.path).lower()))]
        if not candidates:
            unexamined = [t for t in scope if t.authenticity is None]
            message = "当前列表没有判定为假无损的文件。"
            if unexamined:
                message += f"\n\n其中 {len(unexamined)} 首尚未鉴定，要先跑一遍「真假鉴定」吗？"
                if QMessageBox.question(self, "先鉴定？", message) == QMessageBox.Yes:
                    self.run_authenticity()
                return
            QMessageBox.information(self, "无需清理", message)
            return

        dialog = CleanupDialog(candidates, self)
        if dialog.exec() != CleanupDialog.Accepted:
            return

        paths = [t.path for t in candidates]
        mode = dialog.mode

        removed: list[Track] = []
        if mode == MODE_DELETE:
            done, failed = delete_permanently(paths)
            removed = [t for t in self.model.tracks() if not t.path.exists()]
            self._append_log(
                "WARNING", f"已彻底删除 {done} 个文件" + (f"，{len(failed)} 个失败" if failed else "")
            )
            for path, reason in failed:
                self._append_log("ERROR", f"删除失败 {path.name}：{reason}")
        elif mode == MODE_QUARANTINE:
            store = QuarantineStore()
            created, failed = store.move_in(
                [
                    (t.path, t.authenticity.verdict if t.authenticity else "",
                     t.authenticity.detail_text if t.authenticity else "")
                    for t in candidates
                ]
            )
            removed = [t for t in self.model.tracks() if not t.path.exists()]
            self._append_log(
                "WARNING",
                i18n.tr_format(
                    "已隔离 {count} 个文件到 {path}，可在「隔离区管理」中还原",
                    count=len(created),
                    path=store.root,
                ),
            )
            for path, reason in failed:
                self._append_log(
                    "ERROR",
                    i18n.tr_format("隔离失败 {name}：{message}", name=path.name, message=reason),
                )
        else:
            count, error = send_to_recycle_bin(paths)
            if count == 0:
                # 回收站不可用（非 Windows 或被策略禁用）时回退到隔离区，
                # 绝不能因为一个 API 失败就退化成"删除失败但文件也没了"
                self._append_log("WARNING", f"回收站不可用（{error}），改用隔离区")
                store = QuarantineStore()
                created, failed = store.move_in(
                    [
                        (t.path, t.authenticity.verdict if t.authenticity else "",
                         t.authenticity.detail_text if t.authenticity else "")
                        for t in candidates
                    ]
                )
                removed = [t for t in self.model.tracks() if not t.path.exists()]
                self._append_log("WARNING", f"已隔离 {len(created)} 个文件（可还原）")
            else:
                removed = [t for t in self.model.tracks() if not t.path.exists()]
                self._append_log("WARNING", f"已移入回收站 {count} 个文件（可在资源管理器还原）")

        if removed:
            self.model.remove_tracks(removed)
            self._refresh_stats()
        self.status_hint.setText(
            i18n.tr_format("清理完成：{count} 个文件已移出列表", count=len(removed))
            if removed else i18n.tr_text("清理未生效：文件仍存在，请检查权限")
        )

    def open_quarantine(self) -> None:
        """打开隔离区管理（查看判定依据、还原、彻底清除）。"""
        from .cleanup import QuarantineDialog

        dialog = QuarantineDialog(parent=self)
        dialog.exec()

    # ------------------------------------------------------------ 频谱 / 关于

    def show_spectrum(self) -> None:
        """查看选中曲目的频谱图（用于肉眼判断是否有高频截断）。"""
        tracks = self._selected_tracks()
        if not tracks:
            QMessageBox.information(self, "未选中", "请先选中一行，再查看频谱。")
            return
        from .spectrum import open_spectrum

        open_spectrum(tracks[0], self)

    def show_about(self) -> None:
        """关于对话框（版本、依赖、环境诊断信息）。"""
        from .about import AboutDialog

        AboutDialog(self).exec()

    def open_health(self) -> None:
        """曲库体检对话框（缺失封面、标签不全、可疑文件等汇总）。"""
        if not self.model.tracks():
            QMessageBox.information(self, "没有曲目", "请先添加音频文件或文件夹。")
            return
        HealthDialog(self.model.tracks(), self).exec()

    def _show_settings_tab(self, index: int) -> None:
        """切到右侧参数面板的指定页签（供命令面板调用）。

        ``index`` 要夹紧：命令面板里是按下标硬编码的，参数页签增减后旧下标
        可能越界，``setCurrentIndex`` 传越界值会让页签变成空白。
        """
        self.right_tabs.setVisible(True)
        self.right_tabs.setCurrentWidget(self.settings_panel)
        self.settings_panel.tabs.setCurrentIndex(max(0, min(index, self.settings_panel.tabs.count() - 1)))
        self.btn_toggle_panel.setChecked(True)

    def _apply_font_command(self, ui_id: str) -> None:
        """应用界面字体（命令面板入口）。

        ``findData`` 找不到就静默不动：字体 id 可能因为随包字体被裁掉而下线，
        旧配置或旧命令里带着这种 id 时，硬设会抛异常并中断整个命令。
        """
        panel = self.settings_panel
        index = panel.ui_font_combo.findData(ui_id)
        if index >= 0:
            panel.ui_font_combo.setCurrentIndex(index)
            panel.save()

    def _apply_scale_command(self, scale: float) -> None:
        """应用字号缩放（命令面板入口），同样找不到就静默不动。"""
        panel = self.settings_panel
        index = panel.font_scale_combo.findData(scale)
        if index >= 0:
            panel.font_scale_combo.setCurrentIndex(index)
            panel.save()

    def _toggle_setting_widget(self, attr: str) -> None:
        """按属性名切换某个开关控件（命令面板里的各种「（开关）」命令）。

        先找参数面板上的、再找主窗口上的：递归扫描、清理包含疑似等开关在参数面板里，
        「只看无损」「只看问题」在主窗口筛选行里，两类位置不同但命令面板要把它们
        放在一起，靠这个属性名查找统一入口。

        参数面板上的切换后立刻 ``save``：面板的控制项是「改了要保存」的语义，
        命令面板里点一下等于当场生效，不留未保存状态。
        """
        panel_widget = getattr(self.settings_panel, attr, None)
        if panel_widget is not None:
            panel_widget.setChecked(not panel_widget.isChecked())
            self.settings_panel.save()
            return
        window_widget = getattr(self, attr, None)
        if window_widget is not None:
            window_widget.setChecked(not window_widget.isChecked())

    def show_command_palette(self) -> None:
        """命令面板（Ctrl+K）：把所有功能按分组铺成可搜索的一列。

        命令表每次重建、不缓存：主题、字体、语言这些条目是动态的（读写当前配置
        与 i18n），缓存一张静态表会在切换语言后显示错的分组名。

        快捷键只是显示用的提示，实际按键由 ``_init_shortcuts`` 注册 —— 两处刻意
        分开，命令面板不该因为某个快捷键被系统占用就跟着失效。
        """
        commands: list[tuple[str, str, str, object]] = []

        def add(group: str, name: str, shortcut: str, callback) -> None:
            """把一条命令追加进面板（分组、名称、快捷键提示、回调）。

            嵌套定义是为了让 60 多条 ``add(...)`` 语句不必重复写
            ``commands.append((...))``，读起来接近一张表。
            """
            commands.append((group, name, shortcut, callback))

        add("操作", "添加文件", "", self.add_files)
        add("操作", "添加文件夹", "Ctrl+O", self.add_folder)
        add("操作", "一键全自动", "Ctrl+Return", self.run_auto)
        add("操作", "仅本地处理", "", self.run_local_only)
        add("操作", "保存全部变更", "", self.confirm_save_all)
        add("操作", "真假无损鉴定", "", self.run_authenticity)
        add("操作", "清理假无损", "Ctrl+Shift+D", self.run_cleanup)
        add("操作", "一键去重", "Ctrl+Shift+U", self.run_dedup)
        add("操作", "曲库体检", "", self.open_health)
        add("操作", "分轨导出（CUE / SACD ISO）", "", self.run_split_cue)
        add("操作", "编辑标签", "Ctrl+E", self.edit_selected)
        add("操作", "批量编辑标签", "", self.batch_edit_selected)
        add("操作", "撤销标签编辑", "Ctrl+Z", self.undo_last_tag_edit)
        add("操作", "查看频谱", "", self.show_spectrum)
        add("操作", "重命名预览", "", self.rename_preview)
        add("操作", "导出处理报表", "", self.export_report)
        add("操作", "批量导出封面", "", self.export_covers)
        add("操作", "隔离区管理", "", self.open_quarantine)
        add("操作", "收起 / 展开日志", "", self._toggle_log)
        add("操作", "关于音序管家", "F1", self.show_about)

        for index, (title, _) in enumerate(("匹配", "歌词", "写入", "外观", "播放")):
            add("设置", f"打开参数页：{i18n.tr_text(title)}", "", lambda i=index: self._show_settings_tab(i))
        add("设置", "侧栏显示 / 隐藏", "Ctrl+P", self.toggle_settings_panel)

        # ---- 播放（FR-UI-002 / FR-UI-006 / FR-TOOL-001）----
        add("播放", i18n.tr_text("播放 / 暂停"), "空格", self.player_toggle)
        add("播放", i18n.tr_text("上一首"), "Ctrl+←", self.player_prev)
        add("播放", i18n.tr_text("下一首"), "Ctrl+→", self.player_next)
        add("播放", i18n.tr_text("音量 +1 dB"), "Ctrl+↑", lambda: self.player_volume_step(1.0))
        add("播放", i18n.tr_text("音量 -1 dB"), "Ctrl+↓", lambda: self.player_volume_step(-1.0))
        add("播放", i18n.tr_text("静音 / 取消静音"), "", self.player_mute)
        add("播放", i18n.tr_text("均衡器"), "Ctrl+Shift+E", self.toggle_eq_panel)
        add("播放", i18n.tr_text("信号路径"), "", self.toggle_signal_panel)
        add("播放", i18n.tr_text("歌词"), "Ctrl+L", self.show_lyrics_tab)
        add("播放", i18n.tr_text("队列"), "", self.show_queue_tab)
        add("播放", i18n.tr_text("用当前列表替换队列"), "", self.replace_queue_with_tracks)

        add("筛选", "判定：全部", "", lambda: self._select_verdict_filter("all"))
        add("筛选", "判定：真无损", "", lambda: self._select_verdict_filter("true"))
        add("筛选", "判定：假无损", "", lambda: self._select_verdict_filter("fake"))
        add("筛选", "判定：假无损 + 可疑", "", lambda: self._select_verdict_filter("suspect_any"))
        add("筛选", "判定：无法判定", "", lambda: self._select_verdict_filter("unknown"))
        add("筛选", "只看无损（开关）", "", lambda: self._toggle_setting_widget("lossless_check"))
        add("筛选", "只看问题（开关）", "", lambda: self._toggle_setting_widget("problems_check"))

        for name in theme.THEMES:
            add("外观", f"主题：{i18n.tr_theme(name)}", "", lambda n=name: self.apply_theme(n))
        for choice in fonts.UI_CHOICES:
            add("外观", f"界面字体：{choice.name}", "", lambda f=choice.id: self._apply_font_command(f))
        for label, value in (("90%", 0.9), ("100%", 1.0), ("110%", 1.1), ("125%", 1.25)):
            add("外观", f"字号：{label}", "", lambda v=value: self._apply_scale_command(v))

        add("设置", "递归扫描（开关）", "", lambda: self._toggle_setting_widget("recursive_check"))
        add("设置", "清理时包含「疑似」（开关）", "", lambda: self._toggle_setting_widget("suspect_check"))
        add("设置", "每个文件夹生成封面（开关）", "", lambda: self._toggle_setting_widget("cover_check"))
        add("设置", "自动重命名（开关）", "", lambda: self._toggle_setting_widget("rename_check"))
        add("设置", "兼容模式 ID3v2.3（开关）", "", lambda: self._toggle_setting_widget("compat_check"))
        add("设置", "联网匹配（开关）", "", lambda: self._toggle_setting_widget("online_check"))

        dialog = CommandPaletteDialog(commands, self)
        if dialog.exec() == CommandPaletteDialog.Accepted and dialog.selected_command:
            dialog.selected_command()

    def _open_log_dir(self) -> None:
        """在资源管理器中打开日志目录。"""
        import os as _os

        try:
            _os.startfile(self._log_dir_hint())  # type: ignore[attr-defined]
        except OSError as exc:
            self._append_log("ERROR", f"打开日志目录失败：{exc}")

    # ------------------------------------------------------------ 语言

    def apply_language(self, code: str) -> None:
        """切换界面语言：先刷静态文案，再单刷动态文案与判定胶囊。

        顺序有讲究。``localize_tree`` 负责所有通过 ``setText`` 一次性写死的静态
        文案（标签、页签、下拉项）；``_i18n_buttons`` / ``_i18n_labels`` /
        ``_i18n_stat_keys`` 是构造时登记过的、文本会随数据变化的控件，必须按 key
        重新翻译，扫树扫不到它们的正确值。

        判定胶囊只更新文字、不动数量与当前选择：它们是筛选状态，切语言不该
        顺带把用户刚选中的筛选条件重置掉。

        播放区的状态、模式、计数器、偏移不是控件属性而是运行时拼出来的字符串，
        ``localize_tree`` 覆盖不到，所以要单独走 ``_apply_playback_i18n``。

        ``settings.save()`` 失败吞掉：语言已经切了，落盘失败不该让界面卡在半途。
        """
        if code not in i18n.locale_names():
            return
        i18n.set_locale(code)
        self.settings.language = code

        # 先翻译整棵控件树（静态标签、页签、下拉项、菜单、提示），
        # 再用 key 更新工具栏与统计卡，最后刷新表格头。
        for widget in QApplication.topLevelWidgets():
            i18n.localize_tree(widget)
        for btn, key in self._i18n_buttons.items():
            btn.setText(i18n.tr(key))
        for label, key in self._i18n_labels.items():
            label.setText(i18n.tr(key))
        for key, title_key in self._i18n_stat_keys.items():
            self._stat_cards[key].title_label.setText(i18n.tr(title_key))
        # 筛选行的两个复选框：显式按 key 重设，盖掉 localize_tree 反向映射可能
        # 造成的错翻（短译文与别的词条撞字面时，反查会命中原主）。
        # 用 ``tr_text`` 而不是 ``tr``：词条登记在 ``ui_text_main.ROWS`` 里，
        # ``tr`` 只查 ``_TRANSLATIONS``，查不到会把 key 原样吐出来。
        for check, check_key in getattr(self, "_i18n_checks", {}).items():
            check.setText(i18n.tr_text(check_key))
        # 上面刚把两个复选框恢复成完整文案，所以要**作废**紧凑态的缓存：
        # 否则 ``_fit_filter_row`` 看到「上次判过 compact」就直接 return，
        # 紧凑态会永久丢失（切换语言后中文还行、法语/俄语那行立刻撑破）。
        self._checks_compact = None
        self._fit_filter_row()
        # 音质下拉的 7 个条目同理：``无损`` / ``有损`` 的译文与「只看无损」撞字面，
        # 靠反向映射会翻成「无损音源」或残留英文。按 key 逐条重设，顺序即索引。
        for combo, item_keys in getattr(self, "_i18n_combo_items", {}).items():
            for position, item_key in enumerate(item_keys):
                if position < combo.count():
                    combo.setItemText(position, i18n.tr_text(item_key))

        # 判定筛选胶囊：只更新文字，数量和当前选择保持不变
        self._update_verdict_chips()

        # 菜单标题与主题项
        self.lang_menu.setTitle(i18n.tr("menu_language"))
        self.theme_menu.setTitle(i18n.tr("menu_theme"))
        for name, action in self._theme_actions.items():
            action.setText(i18n.tr_theme(name))
        for locale_code, action in self._lang_actions.items():
            blocked = action.blockSignals(True)
            action.setChecked(locale_code == code)
            action.blockSignals(blocked)

        self.model.refresh_all()
        if getattr(self, "inspector", None) is not None:
            self.inspector.refresh()
        # 播放区的动态文案（状态、模式、计数器、偏移）不是控件属性，要单独刷
        if getattr(self, "player_bridge", None) is not None:
            self._apply_playback_i18n()
        try:
            self.settings.save()
        except OSError:
            pass
        self._append_log("INFO", f"界面语言已切换：{i18n.locale_names()[code]}")

    # ------------------------------------------------------------ 主题

    def _preview_appearance(self, ui_id: str, mono_id: str, scale: float) -> None:
        """字体/字号即时预览：只改当前会话，点「保存参数」后才持久化。"""
        fonts.configure(ui_id, mono_id, scale)
        app = QApplication.instance()
        if app is not None:
            app.setFont(fonts.ui_font(13))
        self.apply_theme(self.settings.theme, persist=False, quiet=True)
        self.status_hint.setText(
            i18n.tr_text("字体已预览，点击「保存参数」后生效")
        )

    def apply_theme(self, name: str, *, persist: bool = True, quiet: bool = False) -> None:
        """切换主题：QSS + 自绘常量 + 原生标题栏三处一起改。

        三处都要动，因为它们的取色来源不同：QSS 管标准控件，``theme`` 模块常量
        管 ``paintEvent`` 自绘的部分（播放条、信号面板、迷你条、品牌条），
        ``apply_titlebar`` 管 Windows 原生标题栏 —— 只改 QSS 会出现「面板变亮了
        但标题栏还是黑的」。

        ``persist=False`` 供字体即时预览复用：预览只改当前会话，用户点「保存参数」
        才写盘，否则每调一次字号就会在配置里留一次记录。

        ``quiet=True`` 时不写日志，避免预览路径把日志刷满。
        """
        if name not in theme.THEMES:
            return

        qss = theme.apply_theme(name)
        QApplication.instance().setStyleSheet(qss)
        self.surface.set_theme(name)
        self.settings.theme = name
        for theme_name, action in self._theme_actions.items():
            blocked = action.blockSignals(True)
            action.setChecked(theme_name == name)
            action.blockSignals(blocked)
        self.model.refresh_all()
        for card in self._stat_cards.values():
            card.restyle()
        if getattr(self, "inspector", None) is not None:
            self.inspector.refresh()
        # 播放条/信号面板的颜色来自 theme 常量，切主题必须重刷（TC-GUI-27）
        if getattr(self, "player_bar", None) is not None:
            self.player_bar.apply_theme()
        # 迷你条与播放条同源配色，主题切换也要跟着刷（需求 3）
        if getattr(self, "mini_player", None) is not None:
            self.mini_player.refresh_theme()
        self.player_eq.refresh_texts()
        self.player_eq.refresh_theme()
        self._refresh_signal_panel()
        try:
            from .win_effects import apply_titlebar

            apply_titlebar(
                int(self.winId()),
                dark=not theme.is_light(name),
                caption=theme.BG_BASE,
                border=theme.LINE,
            )
        except Exception:  # noqa: BLE001
            pass
        self.brand_bar.update()
        self.update()
        if persist:
            try:
                self.settings.save()
            except OSError:
                pass
        if not quiet:
            self._append_log("INFO", i18n.tr_format("主题已切换：{name}", name=i18n.tr_theme(name)))

    def _update_verdict_chips(self) -> None:
        """刷新判定胶囊的文字与数量角标。

        有数量才拼后缀：五个胶囊全挂「 0」会让筛选行看起来很吵，而 0 本身
        也不提供信息。
        """
        for label_key, key in self._verdict_filter_items:
            text = i18n.tr(label_key)
            count = self._verdict_counts.get(key, 0)
            if count:
                text = f"{text}  {count}"
            self.verdict_chips[key].setText(text)

    def _on_spec_filter(self) -> None:
        """规格下拉切换：把 ``currentData`` 的区段键交给代理模型。

        取 ``currentData()`` 而不是 ``currentText()``：显示文本是给人看的
        （``44.1 kHz``），筛选要靠稳定的区段键（``sr44100``），文本会随语言变。
        """
        self.proxy.set_spec_filter(str(self.spec_combo.currentData()))

    def _on_tier_filter(self) -> None:
        """音质下拉切换：把档位键交给代理模型（语义「该档及以上」）。

        与 ``_on_spec_filter`` 同一个理由取 ``currentData()``：切语言只改显示
        文本，筛选键不能跟着变。
        """
        self.proxy.set_tier_filter(str(self.tier_combo.currentData()))

    def _fit_filter_row(self) -> None:
        """按当前行宽决定两个复选框显示「完整文案」还是「只留方框 + tooltip」。

        为什么需要它
        ------------
        ``filter_row`` 里有五个控件，但只有搜索框带 stretch，所以行宽不足时
        Qt 会把缺口全压给搜索框；一旦所有控件的硬下限之和超过行宽，Qt 就改为
        让它们互相压盖（画面文字叠字）。1040 最小窗下可用宽只有 624px：

        * zh/ja: 229 + 84×2 + 32 + 140(复选框) = 569 → 放得下，保留文案；
        * en   : 229 + 84×2 + 32 + 212 = 641 → 超 17px；
        * fr/de: 229 + 84×2 + 32 + 272 = 701 → 超 77px。

        fr/de 的完整文案合计 272px，是这一行里唯一还有压缩空间的部分（下拉已
        用 ``minimumContentsLength`` + ``maximumWidth`` 压到 84）。压缩方式不是
        改短翻译（那是另一种质量问题），而是空间不够时把文案搬进 tooltip、
        只留勾选框 —— 空间够时自动恢复。

        判据用**需求量**而不是窗宽阈值：俄语 142px 的「Без потерь」与中文 70px
        的「只看无损」在同一窗宽下结论不同，写死阈值必然在某语言下判错。

        ⚠️ 需求量必须用 ``_check_full_width``（按字体量出的完整文案宽度），
        **不能**用 ``check.sizeHint()``：紧凑态下 sizeHint 只有 34px，用它算
        会让 need 变小 → 判"放得下" → 展开 → need 变大 → 再收缩，在 resize
        回调里无限抖动（实测每帧都在 setText，界面完全卡住）。

        调用点：``resizeEvent``、``apply_language``（译文长度变了）、构造末尾。
        幂等 —— 状态没变就不动控件。
        """
        row = getattr(self, "_filter_row_layout", None)
        search = getattr(self, "search_edit", None)
        if row is None or search is None or search.parentWidget() is None:
            return
        available = search.parentWidget().width()
        if available <= 0:
            # 构造期还没布局，宽度是 0。此时判"放不下"会误降级，等 resize 再说。
            return
        checks = (self.lossless_check, self.problems_check)
        spacing = row.spacing() * (2 + len(checks))
        need = search.minimumWidth() + spacing
        for combo in (self.spec_combo, self.tier_combo):
            # 用 ``maximumWidth`` 夹过的 sizeHint：最大宽是硬上限，实际宽不会超。
            need += min(combo.sizeHint().width(), combo.maximumWidth())
        need += sum(self._check_full_width(c) for c in checks)
        compact = need > available
        if getattr(self, "_checks_compact", None) == compact:
            return
        self._checks_compact = compact
        for check in checks:
            self._apply_check_compact(check, compact)

    def _check_full_width(self, check: QCheckBox) -> int:
        """复选框显示**完整文案**时需要多宽（与当前是否紧凑无关）。

        直接按字体量文字：``QCheckBox`` 的 sizeHint ≈ 文字 advance + 指示框与
        内边距（实测 22px，中英法德一致）。用固定 22 而不是反推，是为了在
        紧凑态（此时 sizeHint 只剩指示框）也能算出完整态的需求。
        """
        key = self._i18n_checks.get(check)
        text = i18n.tr_text(key) if key else check.text().strip()
        return check.fontMetrics().horizontalAdvance(text) + 22

    def _apply_check_compact(self, check: QCheckBox, compact: bool) -> None:
        """把单个复选框切到紧凑态（只有方框，文案进 tooltip）或完整态。

        当前文案从 ``_i18n_checks`` 的 key 取而不是读 ``check.text()``：紧凑态
        下 ``text()`` 是一个空格，直接读会把空格当原文，切回宽窗就恢复不了。
        """
        key = self._i18n_checks.get(check)
        full = i18n.tr_text(key) if key else check.text().strip()
        if compact:
            check.setText(" ")
            check.setToolTip(full)
        else:
            check.setText(full)
            check.setToolTip("")

    # ------------------------------------------------------------ 封面导出

    def export_covers(self) -> None:
        """把列表里的内嵌封面批量导出成图片文件到指定目录。"""
        from ..core.cover import export_covers

        tracks = [t for t in self.model.tracks()
                  if (t.working.cover or t.original.cover)]
        if not tracks:
            QMessageBox.information(self, "没有封面", "列表中没有任何封面。\n"
                                   "可先联网匹配获取封面，或导入已内嵌封面的文件。")
            return
        folder = QFileDialog.getExistingDirectory(self, "选择导出目录")
        if not folder:
            return
        exported, skipped = export_covers(tracks, Path(folder))
        self._append_log("INFO", f"已导出 {exported} 张封面到 {folder}")
        QMessageBox.information(
            self, "导出完成", f"成功导出 {exported} 张封面，跳过 {skipped} 个无封面文件。"
        )

    # ------------------------------------------------------------ 文件夹封面

    def run_folder_covers(self) -> None:
        """独立操作：为每个文件夹生成一张 cover（专辑封面 → 歌手照片）。"""
        from ..core.model import TrackStatus

        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "请稍候", "批处理正在运行，先等它完成。")
            return
        if self.cover_worker is not None and self.cover_worker.isRunning():
            QMessageBox.information(self, "请稍候", "文件夹封面正在生成中。")
            return

        tracks = [
            t for t in self.model.tracks()
            if t.status is not TrackStatus.UNSUPPORTED and t.path.exists()
        ]
        if not tracks:
            QMessageBox.information(self, "没有曲目", "请先添加音频文件。")
            return

        self._set_running(True)
        self.progress.setMaximum(max(1, len(tracks)))
        self.progress.setValue(0)
        self.brand_bar.set_status("生成封面", theme.CYAN)
        self._append_log("INFO", f"开始为 {len(tracks)} 首所在文件夹生成封面")

        self.cover_worker = CoverWorker(self.settings, tracks)
        self.cover_worker.progressChanged.connect(self._on_cover_progress)
        self.cover_worker.summaryReady.connect(self._on_cover_summary)
        self.cover_worker.logMessage.connect(self._append_log)
        self.cover_worker.finished.connect(self._on_folder_covers_finished)
        self.cover_worker.failed.connect(lambda m: self._append_log("ERROR", f"文件夹封面失败：{m}"))
        self.cover_worker.start()

    def _on_folder_covers_finished(self) -> None:
        """文件夹封面任务结束：复位按钮并刷新列表与统计。"""
        self._set_running(False)
        self.brand_bar.set_status("就绪", theme.FG_DIM)
        self.model.refresh_all()
        self._refresh_stats()

    # ------------------------------------------------------------ CUE 分轨导出

    def run_split_cue(self) -> None:
        """分轨导出：整轨 WAV/APE/FLAC + CUE 切成 FLAC 或 WAV，SACD ISO 导出为 DSF。"""
        if self.worker is not None and self.worker.isRunning():
            QMessageBox.information(self, "请稍候", "批处理正在运行，先等它完成。")
            return
        if self.split_worker is not None and self.split_worker.isRunning():
            QMessageBox.information(self, "请稍候", "分轨导出正在进行中。")
            return

        # 选中项或全部里带多轨 CUE 的整轨文件
        scope = self._selected_tracks() or self.model.tracks()
        targets = [
            t for t in scope
            if t.cue is not None and len(t.cue.tracks) > 1 and t.path.exists()
        ]
        if not targets:
            QMessageBox.information(
                self, "没有可导出的整轨",
                "请先添加带 CUE 索引的整轨文件（WAV/APE/FLAC + CUE）或 SACD ISO，"
                "或选中它们。",
            )
            return

        # 选输出目录
        first = targets[0]
        default = str(first.path.parent)
        folder = QFileDialog.getExistingDirectory(
            self, "选择分轨导出目录", self.settings.last_folder or default
        )
        if not folder:
            return

        self._set_running(True)
        self._split_stopped = False
        self.progress.setMaximum(max(1, sum(len(t.cue.tracks) for t in targets)))
        self.progress.setValue(0)
        self.brand_bar.set_status("分轨导出", theme.CYAN)
        self._append_log("INFO", f"开始分轨导出 {len(targets)} 个整轨文件")

        self.split_worker = SplitCueWorker(self.settings, targets, Path(folder))
        self.split_worker.progressChanged.connect(self._on_split_progress)
        self.split_worker.summaryReady.connect(self._on_split_summary)
        self.split_worker.logMessage.connect(self._append_log)
        self.split_worker.finished.connect(self._on_split_finished)
        self.split_worker.failed.connect(lambda m: self._append_log("ERROR", f"分轨导出失败：{m}"))
        self.split_worker.start()

    def _on_split_progress(self, index: int, total: int) -> None:
        """分轨导出进度（按输出的分轨文件数计）。"""
        self.progress.setMaximum(max(1, total))
        self.progress.setValue(index)
        self.status_hint.setText(
            i18n.tr_format("分轨导出 {index} / {total}", index=index, total=total)
        )

    def _on_split_summary(self, summary) -> None:
        """分轨导出汇总文案（成功/跳过/失败计数）。"""
        self.status_hint.setText(i18n.tr_text(summary.text()))

    def _on_split_finished(self) -> None:
        """分轨导出结束。

        ``_split_stopped`` 标记在启动前置为 False、这里读完又置回 False：
        不置回的话，「上一次手动停止」的标记会污染下一次正常结束的文案。
        """
        if self._split_stopped:
            self._append_log("WARNING", "分轨导出已停止")
            self._split_stopped = False
        self._set_running(False)
        self.brand_bar.set_status("就绪", theme.FG_DIM)

    # ------------------------------------------------------------ 重命名 / 报表

    def rename_preview(self) -> None:
        """按当前模板对全表曲目生成重命名计划并预览（不动文件）。"""
        tracks = [t for t in self.model.tracks() if t.status is not TrackStatus.UNSUPPORTED]
        if not tracks:
            QMessageBox.information(self, "没有曲目", "请先添加音频文件。")
            return
        self._run_rename(tracks, scope=i18n.tr_text("列表全部曲目"))

    def rename_folder(self) -> None:
        """按标签统一重命名「选中项所在目录」的全部曲目。

        与「重命名预览」的区别只在范围：文件名与标签的一致性通常是**按专辑**
        对齐的（一张专辑一套命名规则），逐首右键去改既慢又容易漏，所以这里
        以选中项所在目录为单位整批处理。
        """
        selected = self._selected_tracks()
        if not selected:
            return
        folders = {t.path.parent for t in selected}
        tracks = [
            t for t in self.model.tracks()
            if t.path.parent in folders and t.status is not TrackStatus.UNSUPPORTED
        ]
        if not tracks:
            QMessageBox.information(
                self, i18n.tr_text("没有曲目"),
                i18n.tr_text("所选目录下没有可重命名的曲目。"),
            )
            return
        name = next(iter(folders)).name if len(folders) == 1 else i18n.tr_format(
            "{count} 个目录", count=len(folders)
        )
        self._run_rename(
            tracks,
            scope=i18n.tr_format("{name}（{count} 首）", name=name, count=len(tracks)),
        )

    def _run_rename(self, tracks: list[Track], scope: str) -> None:
        """按当前模板生成计划 → 预览 → 执行。"""
        self.settings_panel.apply_to(self.settings)
        bad = rename_mod.unknown_fields(self.settings.rename_template)
        if bad:
            QMessageBox.warning(
                self, "模板字段无效",
                "重命名模板里有无法识别的字段："
                + "、".join(f"{{{b}}}" for b in bad)
                + "\n\n这些字段会被替换成空，文件名会缺段。"
                "请先在参数面板里改正模板（可用字段：歌手 / 歌名 / 专辑 / 曲目 / 年份 等）。",
            )
            return
        plan = rename_mod.build_plan(tracks, self.settings.rename_template)
        if not plan.pending and not plan.blocked:
            QMessageBox.information(
                self, "无需重命名",
                f"{scope}：按当前模板，所有文件命名已符合规则。",
            )
            return
        dialog = RenamePreviewDialog(plan, self)
        if dialog.exec() != RenamePreviewDialog.Accepted:
            return
        success, failed = rename_mod.execute_plan(plan)
        for item in plan.items:
            if item.changed and item.ok:
                old_lrc = lyrics_mod.sidecar_path(item.old_path)
                if old_lrc.exists():
                    try:
                        old_lrc.rename(lyrics_mod.sidecar_path(item.new_path))
                    except OSError:
                        pass
        self.model.refresh_all()
        self._append_log("INFO", f"重命名完成（{scope}）：成功 {success}，失败 {failed}")
        QMessageBox.information(self, "完成", f"成功 {success} 项，失败 {failed} 项。")

    def export_report(self) -> None:
        """把当前列表导出成 CSV 处理报表。

        文件名给一个基于时间的默认值并落在上次使用的目录：用户多半是「先看
        一眼再决定放哪」，直接给空路径会每次都要手动导航。
        """
        tracks = self.model.tracks()
        if not tracks:
            QMessageBox.information(self, "没有数据", "列表为空，无可导出内容。")
            return
        default = str(Path(self.settings.last_folder or ".") / report_mod.default_report_name())
        path, _ = QFileDialog.getSaveFileName(self, "导出处理报表", default, "CSV (*.csv)")
        if not path:
            return
        try:
            report_mod.export_csv(tracks, path)
        except OSError as exc:
            QMessageBox.critical(self, "导出失败", str(exc))
            return
        self._append_log("INFO", f"报表已导出：{path}")
        QMessageBox.information(self, "导出完成", f"已保存到：\n{path}")

    # ------------------------------------------------------------ 设置

    def _on_settings_changed(self) -> None:
        # 参数修改只标记「未保存」，不再自动落盘；用户点「保存参数」才生效
        """参数被修改：只标记「未保存」，不落盘也不立即生效。

        这是「保存才生效」这条约定的执行点。自动落盘会让用户失去「改坏了能
        改回来」的机会，也违背参数面板上那个显式保存按钮的存在意义。
        """
        self.status_hint.setText(
            i18n.tr_text("参数已修改，点击右侧「保存参数」才会生效")
        )

    def _on_settings_saved(self) -> None:
        """参数保存后**立即**把播放相关设置推给引擎，不等下一首。

        以前这里只改状态栏文本，用户切换输出模式/设备/后端、改音量或 DSP
        旁路后必须重开一首才生效（反馈 3）。现在统一重放一遍：所有 setter
        都是幂等的，且引擎内部在 PLAYING/PAUSED 时会自行 reconnect。
        """
        self.status_hint.setText(i18n.tr_text("参数已保存"))
        # 模式切换检测放在最前面：即使引擎不可用，切到独占也必须提醒
        mode = str(getattr(self.settings, "playback_output_mode", "shared") or "shared")
        previous = getattr(self, "_last_output_mode", mode)
        just_switched = mode != previous
        self._last_output_mode = mode
        if just_switched and mode in ("exclusive", "exclusive_strict"):
            self._maybe_announce_exclusive(force=True)
            # 用户在提醒里选了「改回共享」：以改后的模式为准，别再推独占
            mode = str(getattr(self.settings, "playback_output_mode", "shared") or "shared")
        bridge = getattr(self, "player_bridge", None)
        if bridge is None:
            return
        # 输出模式（会写回 settings 的布尔镜像并在播放中重连）
        bridge.set_output_mode(mode)
        # 设备 + 后端（同样在播放中重连）
        bridge.set_output(
            device=str(getattr(self.settings, "playback_device", "") or ""),
            backend=str(getattr(self.settings, "playback_output_backend", "") or ""),
        )
        # 全局 DSP 直通 / 音量 / EQ 开关与曲线
        bridge.set_bypass(bool(getattr(self.settings, "playback_dsp_bypass", True)))
        bridge.set_volume(float(getattr(self.settings, "playback_volume_db", 0.0) or 0.0))
        bridge.set_eq_enabled(bool(getattr(self.settings, "playback_eq_enabled", False)))
        bridge.set_eq_gains(list(getattr(self.settings, "playback_eq_gains", []) or []))
        # 信号路径面板立刻反映新链路（反馈 2：设置变化就刷新）
        self._refresh_signal_panel()
        self._refresh_dop_state()   # 模式/后端/设备都可能变了：DoP 能力重算
        self._refresh_device_status()
        self._append_log("INFO", i18n.tr_text("播放参数已即时应用到当前播放"))

    def _on_output_device_refresh(self, backend_key: str) -> None:
        """后端切换后重建设备下拉，并清掉不属于新后端的旧设备选择。

        设备表由 ``PlayerBridge`` 持有（设备枚举只能在桥接层做），面板只发后端键。
        旧设备名在新后端的 ``name`` 集合里找不到时回到「系统默认设备」，否则
        引擎会拿着一个属于别的 hostapi 的设备名去开流。
        """
        key = str(backend_key or "mme")
        devices = self.player_bridge.list_output_devices(key)
        names = {
            str(entry.get("name") or "")
            for entry in devices
            if isinstance(entry, dict) and str(entry.get("name") or "")
        }
        current = str(getattr(self.settings, "playback_device", "") or "")
        if current and current not in names:
            self.settings.playback_device = ""
        # scoped=True：已经按后端过滤，显示纯设备名，不再重复 hostapi 前缀。
        self.settings_panel.set_output_devices(devices, scoped=True)
        # 换后端后热插拔基线必须重建（新后端的设备名集合与旧后端没有可比性），
        # 且 ASIO 可用性与当前后端无关、但要重算一次提示状态。
        watcher = getattr(self, "_device_watcher", None)
        if watcher is not None:
            watcher.reset(key)
        self._asio_present(refresh=True)
        # 设备表刚变过：原因文案必须重探，否则 tooltip 会停在旧结论上
        # （例如用户刚拔掉 ASIO 声卡，界面还写着"可用"）。
        _asio_reason_text(refresh=True)
        self._refresh_asio_state()
        self._refresh_dop_state()
        self._refresh_device_status()

    # ------------------------------------------------------------ 日志与状态

    def _append_log(self, level: str, message: str) -> None:
        """向运行日志追加一条带时间戳与级别颜色的记录。

        正文必须转义（``_escape``）：日志以 HTML 渲染，歌名里一个 ``<`` 就能
        把后半行吞掉、或者把整段变斜体，用户看到的日志与实际内容不符。

        追加后滚到底部：日志是「流」的语义，停在历史位置会让人以为任务卡住了。
        """
        color = LEVEL_COLORS.get(level.upper(), theme.FG_DIM)
        stamp = datetime.now().strftime("%H:%M:%S")
        text = i18n.tr_text(str(message))
        self.log_view.appendHtml(
            f'<span style="color:{theme.FG_MUTE}">{stamp}</span>'
            f'<span style="color:{color}">&nbsp;&nbsp;{_escape(text)}</span>'
        )
        bar = self.log_view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _refresh_stats(self) -> None:
        """重算统计卡数字、判定胶囊计数、空状态与状态栏汇总。

        判定计数里 ``suspect_any`` 是**并集**：假无损也要计入「假无损 + 可疑」
        这一格，因为它确实是可疑项。少加这一次会让筛出来的行数比角标上写的多。

        ``empty_state.setVisible(not tracks)`` 放在这里而不是入库处：统计是
        所有变更路径的公共汇合点，放这里才能覆盖导入、移除、清空、去重清理。
        """
        tracks = self.model.tracks()
        stats = report_mod.summarize(tracks)
        lossless = sum(1 for t in tracks if t.info.lossless)
        suspect = sum(1 for t in tracks if t.authenticity is not None
                      and t.authenticity.is_suspicious)
        values = {
            "total": len(tracks),
            "lossless": lossless,
            "suspect": suspect,
            "done": stats.get("完成", 0),
            "review": stats.get("待人工确认", 0),
            "failed": stats.get("失败", 0),
        }
        for key, value in values.items():
            card = self._stat_cards.get(key)
            if card is not None:
                card.set_value(value)

        from ..core.authenticity import group_of

        counts = {key: 0 for _, key in self._verdict_filter_items}
        counts["all"] = len(tracks)
        for track in tracks:
            group = (
                group_of(track.authenticity.verdict)
                if track.authenticity is not None
                else "unknown"
            )
            if group == "true":
                counts["true"] += 1
            elif group == "fake":
                counts["fake"] += 1
                counts["suspect_any"] += 1
            elif group == "suspect":
                counts["suspect_any"] += 1
            else:
                counts["unknown"] += 1
        self._verdict_counts = counts
        self._update_verdict_chips()

        self.empty_state.setVisible(not tracks)
        if not tracks:
            self.status_hint.setText(
                i18n.tr_text("拖入音频文件，或点击「添加文件夹」")
            )
        else:
            hint = i18n.tr_format(
                "共 {total} 首 · 无损 {lossless} · 完成 {done} · 待确认 {review} · 失败 {failed}",
                total=len(tracks),
                lossless=lossless,
                done=values["done"],
                review=values["review"],
                failed=values["failed"],
            )
            if suspect:
                hint += i18n.tr_format(" · 假无损 {suspect}", suspect=suspect)
            self.status_hint.setText(hint)

    def _on_stat_clicked(self, key: str) -> None:
        """点统计卡直接跳筛选：总数=清条件，无损=切复选框，可疑=切胶囊。

        「总数」要把三种条件一起清掉（搜索词 + 两个复选框）：只清计数不清条件，
        点完卡片列表还是筛过的样子，用户会以为这个卡片坏了。

        ``review`` / ``failed`` 只在未勾选时打开「只看问题」，已勾选则保持 ——
        这两类都属于「有问题」，再点一次本该保持筛选而不是关掉。
        """
        if key == "total":
            self.search_edit.clear()
            self.lossless_check.setChecked(False)
            self.problems_check.setChecked(False)
        elif key == "lossless":
            self.lossless_check.setChecked(not self.lossless_check.isChecked())
        elif key == "suspect":
            self._select_verdict_filter("suspect_any")
        elif key in ("review", "failed"):
            if not self.problems_check.isChecked():
                self.problems_check.setChecked(True)

    def _log_dir_hint(self) -> str:
        """日志目录的展示用路径；目录不可写时返回占位文字。

        不抛异常：这个值只用于界面提示与「打开日志目录」按钮，取不到时应当
        让按钮照常显示、点了给出错误日志，而不是让整个关于页崩掉。
        """
        try:
            from ..core.paths import log_dir

            return str(log_dir())
        except OSError:
            return "(不可写)"

    def closeEvent(self, event) -> None:  # noqa: N802
        """关闭窗口：先处理在跑的任务与未保存参数，再按设置决定收托盘还是真退出。

        顺序是刻意的：任务确认 → 等线程收尾 → 未保存参数 → 托盘分流。
        把参数确认放在线程收尾之后，是因为线程收尾期间可能仍在改 settings，
        先问再等会让用户的选择被覆盖。

        批处理退出时 ``wait(3000)`` 有上限：写盘可能卡在杀毒软件上，
        无限等会让窗口再也关不掉；超时后直接退出，已写入的文件不回滚（弹窗里
        已明确告知）。

        未保存参数**绝不静默自动保存** —— 否则「保存才生效」就是一句空话，
        关窗口一样能改配置。

        默认动作是收托盘而不是退出（音乐不停），只有用户显式选了「直接退出」
        才走 ``_finish_quit`` 的完整清理。
        """
        if self.worker is not None and self.worker.isRunning():
            reply = QMessageBox.question(
                self,
                "任务进行中",
                "批处理尚未完成，确定退出吗？\n（已写入的文件不会回滚）",
            )
            if reply != QMessageBox.Yes:
                event.ignore()
                return
            self.worker.cancel()
            self.worker.wait(3000)
        if self.scan_worker is not None and self.scan_worker.isRunning():
            self.scan_worker.requestInterruption()
            self.scan_worker.wait(2000)
        if (
            self.revert_scan_worker is not None
            and self.revert_scan_worker.isRunning()
        ):
            self.revert_scan_worker.requestInterruption()
            self.revert_scan_worker.wait(2000)
        # 未保存的参数修改：明确让用户选择，绝不静默自动保存 ——
        # 否则「保存才生效」就是一句空话，关窗口一样能改配置
        if self.settings_panel.is_dirty():
            box = QMessageBox(self)
            box.setWindowTitle("有未保存的参数")
            box.setIcon(QMessageBox.Question)
            box.setText(i18n.tr_text("参数面板有未保存的修改，退出前要保存吗？"))
            save_btn = box.addButton("保存并退出", QMessageBox.AcceptRole)
            box.addButton("不保存", QMessageBox.DestructiveRole)
            cancel_btn = box.addButton("取消", QMessageBox.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if clicked is cancel_btn:
                event.ignore()
                return
            if clicked is save_btn:
                self.settings_panel.save()
        # 分流：默认收缩托盘（音乐不停），选「直接退出」才走完整清理
        if (
            str(getattr(self.settings, "ui_close_action", "tray") or "tray") == "tray"
            and getattr(self, "tray_icon", None) is not None
        ):
            self._hide_to_tray()
            event.ignore()
            return
        self._finish_quit()
        event.accept()

    def _finish_quit(self) -> None:
        """唯一一处完整退出清理（关闭按钮的 quit 分支与托盘菜单共用）。"""
        if getattr(self, "_quitting", False):
            return
        self._quitting = True
        timer = getattr(self, "_device_watch_timer", None)
        if timer is not None:
            timer.stop()
        self._save_view_state()
        self._save_playback_session()
        if getattr(self, "tray_icon", None) is not None:
            self.tray_icon.hide()
        if getattr(self, "mini_player", None) is not None:
            self.mini_player.hide()
        remove_listener(self._log_listener)
        # 必须最后摘过滤器：上面几步（存会话、关引擎、停定时器）仍会有事件
        # 经过 eventFilter，提前摘掉会让退出过程本身少掉视口重排的自愈机会。
        self.detach_global_event_filter()

    def _save_playback_session(self) -> None:
        """退出：写会话 → 关引擎（先关流再退，避免 PortAudio 卸载噪音）。"""
        bridge = getattr(self, "player_bridge", None)
        if bridge is None:
            return
        try:
            if bool(getattr(self.settings, "playback_restore_session", True)):
                if bridge.save_session():
                    log.debug("播放会话已保存")
        except Exception:  # noqa: BLE001 - 退出路径不能抛
            log.exception("保存播放会话失败")
        try:
            bridge.shutdown()
        except Exception:  # noqa: BLE001
            log.exception("关闭播放引擎失败")

    def _save_view_state(self) -> None:
        """退出时保存列宽、隐藏列与排序，下次打开保持原样。"""
        header = self.table.horizontalHeader()
        count = self.table.model().columnCount()
        self.settings.column_widths = [header.sectionSize(i) for i in range(count)]
        self.settings.hidden_columns = [
            i for i in range(count) if self.table.isColumnHidden(i)
        ]
        self.settings.sort_column = header.sortIndicatorSection()
        self.settings.sort_order = 1 if header.sortIndicatorOrder() == Qt.DescendingOrder else 0
        self.settings.view_state_saved = True
        try:
            self.settings.save()
        except OSError:
            pass


def _escape(text: str) -> str:
    """把文本转义成可安全嵌入 Qt 富文本（HTML）的形式。

    日志与状态栏都用 HTML 渲染，歌名或路径里天然带着 ``&``、``<``、``>``
    （例如 ``AC/DC & Friends <Live>``），不转义会被当成标签解析，轻则丢字，
    重则整行样式错乱。
    """
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
