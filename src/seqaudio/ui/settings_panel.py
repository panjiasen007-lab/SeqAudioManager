"""参数设置面板：卡片式分组，新手一眼看懂，进阶用户全部可调。"""

from __future__ import annotations

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QListWidget,
    QListWidgetItem,
    QAbstractSpinBox,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.config import Settings
from ..player import devices as player_devices
from ..player.constants import OutputMode
from ..core.model import ConflictMode, LyricsMode
from ..core.rename import DEFAULT_TEMPLATE
from . import fonts, i18n, theme
from .widgets import Card


class SettingsPanel(QWidget):
    settingsChanged = Signal()   # 有未保存的修改（不再自动落盘，仅标记脏）
    saved = Signal()             # 「保存参数」成功后发出，主窗口据此刷新依赖设置的状态
    appearancePreviewChanged = Signal(str, str, float)  # 字体/字号预览（id, id, scale）
    # 后端变了 → 请求主窗口重新枚举设备（设备表由 PlayerBridge 持有，面板不碰 player）
    outputDeviceRefreshRequested = Signal(str)
    # 需要重新问一次「这台设备能不能直出 DoP」→ 请求主窗口去问引擎。
    # 为什么是信号而不是面板自己问：DoP 能力要走引擎的独占总线判定与
    # check_output_settings 探测，面板不该 import 引擎（UI 层拿到 player 对象
    # 就会有人顺手开流）。主窗口接住信号 → bridge.dop_capability() → 回填
    # set_dop_available()，与 outputDeviceRefreshRequested 同一套分工。
    dopCapabilityRefreshRequested = Signal()

    def __init__(self, settings: Settings, parent=None):
        """构建右侧参数面板：五个页签 + 底部固定保存条。

        页签按「用户思考顺序」而非代码模块划分：匹配 → 歌词 → 写入 → 外观 → 播放。
        写盘相关的五张卡片（写入/水印/重命名/扫描/去重）挤在同一个页里，是因为它们
        共享同一个心智动作「处理完要不要动文件」。

        每个页签内套一层 ``QScrollArea`` 且 ``setWidgetResizable(True)``：面板宽度
        可拖到 900px，卡片高度之和会超过窗口高度，不套滚动区在矮屏上会把底部保存条
        挤到窗口外面 —— 保存条是**必须常在**的，所以它不进页签、直接挂在 root 布局。

        ``_sticky_notice`` 与 ``_auto_downgrading`` 是 E11 的两个状态位：严格模式被
        自动降级时那条说明必须"粘住"，不能被后续能力摘要冲掉，详见
        ``_set_capability_hint``。

        构造最后 ``load_from`` + ``_set_dirty(False)``：先把全部控件按 settings 填好，
        再把脏标记清干净，否则载入过程每个 ``setChecked`` 都会把自己标成「未保存」。

        ``setMaximumWidth(900)`` 而不是 560：窗口最大化时右侧面板能真正吃到空间，
        不留下一条空白（需求 5）。
        """
        super().__init__(parent)
        self.settings = settings
        self._loading = False
        self._dirty = False
        # E11：严格模式被自动降级时那条说明是"sticky"的——后续能力摘要/测试结果
        # 都不能把它冲掉；只有用户主动切模式或换设备/后端才清。
        self._sticky_notice = ""
        self._last_base_hint = ""
        self._auto_downgrading = False
        #: 设备名 → 该设备上报的声道数（set_output_devices 填充）
        self._device_channels: dict[str, int] = {}
        self.setMinimumWidth(380)
        # 上限放宽到 900：窗口最大化/变宽时右侧参数面板能真正用上空间，
        # 而不是被 560px 硬顶住、留一条空白（需求 5）。
        self.setMaximumWidth(900)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        # 参数分页：匹配 / 歌词 / 写入 / 外观 / 播放；保存条固定在底部
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        groups = (
            ("匹配", [self._build_match_card(), self._build_source_card()]),
            ("歌词", [self._build_lyrics_card()]),
            (
                "写入",
                [
                    self._build_write_card(),
                    self._build_watermark_card(),
                    self._build_rename_card(),
                    self._build_scan_card(),
                    self._build_dedup_card(),
                ],
            ),
            (
                i18n.tr("source_page_title"),
                [
                    self._build_source_order_card(
                        "metadata", i18n.tr("source_group_metadata"),
                        0),
                    self._build_source_order_card(
                        "lyrics", i18n.tr("source_group_lyrics"),
                        1),
                    self._build_source_order_card(
                        "cover", i18n.tr("source_group_cover"),
                        2),
                ],
            ),
            ("外观", [self._build_appearance_card(), self._build_ui_card()]),
            (
                "播放",
                [
                    self._build_output_card(),
                    self._build_buffer_card(),
                    self._build_playback_card(),
                    self._build_library_card(),
                ],
            ),
        )
        for title, cards in groups:
            page = QWidget()
            page_layout = QVBoxLayout(page)
            page_layout.setContentsMargins(8, 8, 4, 8)
            page_layout.setSpacing(10)
            for card in cards:
                page_layout.addWidget(card)
            page_layout.addStretch(1)

            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            scroll.setWidget(page)
            self.tabs.addTab(scroll, title)

        root.addWidget(self.tabs, 1)
        root.addWidget(self._build_save_bar())

        self._install_wheel_guard()
        self.load_from(settings)
        self._set_dirty(False)

    # ------------------------------------------------------------ 滚轮路由（v1.8.1 用户反馈）

    def _install_wheel_guard(self) -> None:
        """把「滚轮改参数」拦下来，转给**外层**滚动区的垂直滚动条。

        用户反馈：在参数页滚滚轮，"滚着滚着鼠标移动到里面的参数位置时，里面
        的参数也跟着滚动了"。Qt 的默认行为确实如此——QComboBox / QSpinBox /
        QDoubleSpinBox 在有滚轮悬停时会**直接改值**，QSlider 会**直接改音量/
        缓冲**，QTableWidget 会自己滚自己的行。这些都不是用户想要的：滚轮在
        这个面板里只该做一件事——滚外层那条滚动条。

        实现是一个事件过滤器：拦下这几类控件的 Wheel 事件（拦下即"消费"，
        控件本身的滚轮行为不会发生），按滚轮方向去拨**所属 QScrollArea** 的
        垂直滚动条。控件照常可以点开下拉、拖动滑块、键盘步进——只是不再
        被"路过"的滚轮误改。
        """
        if getattr(self, "_wheel_guard", None) is None:
            self._wheel_guard = _WheelGuard(self)

        targets: list[QWidget] = []
        for cls in (QComboBox, QAbstractSpinBox, QSlider, QTableWidget):
            targets.extend(self.findChildren(cls))
        seen: set[int] = set()
        for widget in targets:
            if widget is None or id(widget) in seen:
                continue
            seen.add(id(widget))
            widget.installEventFilter(self._wheel_guard)

    # ------------------------------------------------------------ 卡片构建

    def _build_match_card(self) -> Card:
        """匹配与覆盖卡片：已有标签怎么处理、置信度阈值、CUE 补全。

        阈值下限 0.30 而不是 0：阈值调到 0 等于「任何结果都自动写入」，
        低分结果的破坏力远大于省下的手工时间，不给这个选项。

        ``setSingleStep(0.05)``：0.01 的步进要按十几次才动一格，实际没人这么用。
        """
        card = Card("匹配与覆盖")
        self.conflict_combo = QComboBox()
        for mode in ConflictMode:
            self.conflict_combo.addItem(mode.value, mode)
        self.conflict_combo.currentIndexChanged.connect(self._notify)

        self.threshold_spin = QDoubleSpinBox()
        self.threshold_spin.setRange(0.30, 0.95)
        self.threshold_spin.setSingleStep(0.05)
        self.threshold_spin.setDecimals(2)
        self.threshold_spin.setToolTip(
            "低于该置信度的结果不会自动写入，转入「待人工确认」\n调低＝更激进，调高＝更严格"
        )
        self.threshold_spin.valueChanged.connect(self._notify)

        card.add_form([("已有标签", self.conflict_combo), ("置信度阈值", self.threshold_spin)])

        self.cue_check = QCheckBox("用 CUE 信息补全整轨标签")
        self.cue_check.toggled.connect(self._notify)
        card.add_widget(self.cue_check)
        return card

    def _build_source_card(self) -> Card:
        """联网数据源卡片：总开关 + 六个源 + 并发 / 超时 / 代理。

        六个源之间是**优先级链**而不是平级开关：MusicBrainz 是元数据主源，
        iTunes / 网易云 / QQ 音乐是兜底，LRCLIB / CAA 分别只管歌词与封面。
        所以它们各自可关 —— 用户可能只信任其中一个源的元数据。

        并发上限写死 8 而不是 32：这些公开接口都有速率限制，超过 8 并发基本等于
        排队送 429，用户看到的只是「变慢了还老失败」。

        代理留空表示用系统代理，不做任何探测：程序没有能力可靠判断系统代理是否
        可用，猜错会让所有请求都走错通道。
        """
        card = Card("联网数据源")

        self.online_check = QCheckBox("启用联网匹配与歌词下载")
        self.online_check.toggled.connect(self._notify)
        card.add_widget(self.online_check)

        self.mb_check = QCheckBox("MusicBrainz · 元数据主源")
        self.caa_check = QCheckBox("Cover Art Archive · 封面")
        self.lrclib_check = QCheckBox("LRCLIB · 歌词主源")
        self.itunes_check = QCheckBox("iTunes Search · 元数据/封面（Apple 公开接口）")
        self.netmusic_check = QCheckBox("网易云 · 元数据/歌词/封面（兜底）")
        self.qqmusic_check = QCheckBox("QQ音乐 · 元数据/歌词/封面（兜底）")
        self.local_lyrics_check = QCheckBox("优先使用本地已有歌词")
        for widget in (self.mb_check, self.caa_check, self.lrclib_check,
                       self.itunes_check, self.netmusic_check, self.qqmusic_check,
                       self.local_lyrics_check):
            widget.toggled.connect(self._notify)
            card.add_widget(self._indent(widget))

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self._dim_label("并发"))
        self.concurrency_spin = QSpinBox()
        self.concurrency_spin.setRange(1, 8)
        self.concurrency_spin.setToolTip("同时进行的检索数量，过高容易被数据源限流")
        self.concurrency_spin.valueChanged.connect(self._notify)
        row.addWidget(self.concurrency_spin, 1)

        row.addWidget(self._dim_label("超时"))
        self.timeout_spin = QDoubleSpinBox()
        self.timeout_spin.setRange(3.0, 60.0)
        self.timeout_spin.setSingleStep(1.0)
        self.timeout_spin.setSuffix(" s")
        self.timeout_spin.valueChanged.connect(self._notify)
        row.addWidget(self.timeout_spin, 1)
        card.add_layout(row)

        # AcoustID API Key 属于「凭据」而不是「开关」，所以放在数据源卡片末尾、
        # 与代理并列的位置。回显用 Password：key 是凭据，明晃晃摆在设置界面里
        # 会被截图、录屏、远程协助顺手泄露。
        key_row = QHBoxLayout()
        key_row.setSpacing(8)
        key_row.addWidget(self._dim_label(i18n.tr("acoustid_key_label")))
        self.acoustid_key_edit = QLineEdit()
        self.acoustid_key_edit.setEchoMode(QLineEdit.Password)
        self.acoustid_key_edit.setPlaceholderText("xxxxxxxx")
        self.acoustid_key_edit.editingFinished.connect(self._on_acoustid_key_changed)
        key_row.addWidget(self.acoustid_key_edit, 1)
        card.add_layout(key_row)
        card.add_widget(self._indent(self._dim_label(i18n.tr("acoustid_key_hint"))))

        proxy_row = QHBoxLayout()
        proxy_row.setSpacing(8)
        proxy_row.addWidget(self._dim_label("代理"))
        self.proxy_edit = QLineEdit()
        self.proxy_edit.setPlaceholderText("留空使用系统代理")
        self.proxy_edit.editingFinished.connect(self._notify)
        proxy_row.addWidget(self.proxy_edit, 1)
        card.add_layout(proxy_row)
        return card

    #: 三类接力链的元数据：分组键 → (顺序字段, 禁用字段, 默认顺序, 源键→i18n key)。
    #:
    #: 集中成一张表而不是写三份几乎相同的构建代码：三处各写一遍的话，日后想
    #: 改「上移按钮移到边界时置灰」这类交互，很容易漏改其中一组。
    _SOURCE_GROUPS: dict[str, tuple[str, str, tuple[str, ...], dict[str, str]]] = {
        "metadata": (
            "metadata_source_order", "metadata_sources_disabled",
            ("netmusic", "qqmusic", "musicbrainz", "itunes"),
            {
                "netmusic": "source_netmusic",
                "qqmusic": "source_qqmusic",
                "musicbrainz": "source_musicbrainz",
                "itunes": "source_itunes",
            },
        ),
        "lyrics": (
            "lyrics_source_order", "lyrics_sources_disabled",
            ("netmusic", "qqmusic", "lrclib"),
            {
                "netmusic": "source_netmusic",
                "qqmusic": "source_qqmusic",
                "lrclib": "source_lrclib",
            },
        ),
        "cover": (
            "cover_source_order", "cover_sources_disabled",
            ("candidate", "coverart", "itunes"),
            {
                "candidate": "source_candidate",
                "coverart": "source_coverart",
                "itunes": "source_itunes",
            },
        ),
    }

    def _build_source_order_card(self, group: str, title: str, index: int) -> Card:
        """构建一组「数据源顺序 + 启用状态」卡片。

        ``index`` 只用来避免控件属性重名（``source_list_0/1/2``）：三个分组的
        构建逻辑完全相同，属性名必须可区分，否则后建的那个会覆盖前面的引用。
        """
        order_field, disabled_field, default, labels = self._SOURCE_GROUPS[group]
        card = Card(title)
        listing = QListWidget()
        listing.setObjectName(f"source_list_{index}")
        listing.setDragDropMode(QListWidget.NoDragDrop)
        listing.setSelectionMode(QListWidget.SingleSelection)
        # 固定高度按条目数算：默认高度会撑满卡片，三项的列表留一大片空白很难看
        listing.setFixedHeight(min(len(default), 8) * 28 + 6)
        for key in default:
            item = QListWidgetItem(i18n.tr(labels[key]))
            item.setData(Qt.UserRole, key)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked)
            listing.addItem(item)
        card.add_widget(listing)

        button_row = QHBoxLayout()
        button_row.setSpacing(6)
        up = QPushButton(i18n.tr("source_move_up"))
        down = QPushButton(i18n.tr("source_move_down"))
        up.setObjectName(f"source_up_{index}")
        down.setObjectName(f"source_down_{index}")
        button_row.addWidget(up)
        button_row.addWidget(down)
        button_row.addStretch(1)
        card.add_layout(button_row)

        # 勾选状态也标脏：用户可能只取消勾选而不动顺序
        listing.itemChanged.connect(lambda _item: self._notify())
        up.clicked.connect(lambda: self._move_source(listing, -1))
        down.clicked.connect(lambda: self._move_source(listing, 1))
        card.add_widget(self._indent(self._dim_label(i18n.tr("source_disabled_hint"))))

        self._source_lists = getattr(self, "_source_lists", {})
        self._source_lists[group] = listing
        self._source_buttons = getattr(self, "_source_buttons", {})
        self._source_buttons[group] = (up, down)
        return card

    @staticmethod
    def _move_source(listing: QListWidget, delta: int) -> None:
        """把当前选中项在同组内上/下移一格。

        移动时**连勾选状态一起搬**：只搬文本会让「已禁用」的项在移动后
        突然变成启用，那是最容易让人以为设置没保存的一种错。
        """
        row = listing.currentRow()
        target = row + delta
        if row < 0 or target < 0 or target >= listing.count():
            return
        item = listing.takeItem(row)
        listing.insertItem(target, item)
        listing.setCurrentRow(target)

    def _load_source_group(self, group: str, source=None) -> None:
        """按设置里的顺序与禁用名单重建列表。

        顺序先过 ``parse_order``：它会把「配置里没写但属于默认集合」的源补到
        末尾 —— 新版新增源时，老用户也能在列表里看到它，而不是永久缺失。
        """
        order_field, disabled_field, default, labels = self._SOURCE_GROUPS[group]
        from ..net.aggregator import parse_order

        listing = self._source_lists[group]
        order = parse_order(str(getattr(source, order_field, "") or ""), default)
        raw_disabled = str(getattr(source, disabled_field, "") or "")
        disabled = {piece.strip().lower() for piece in raw_disabled.split(",") if piece.strip()}
        # 重建期间屏蔽 itemChanged：否则每加一项都会触发一次 _notify，
        # 面板一打开就是脏状态。
        blocked = listing.blockSignals(True)
        try:
            listing.clear()
            for key in order:
                item = QListWidgetItem(i18n.tr(labels[key]))
                item.setData(Qt.UserRole, key)
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Unchecked if key in disabled else Qt.Checked)
                listing.addItem(item)
        finally:
            listing.blockSignals(blocked)

    def _save_source_group(self, group: str, settings) -> None:
        """把列表顺序与勾选状态写回设置字段。

        顺序按列表当前排列拼串，**包含被禁用的项**：顺序表达「先试谁」，
        禁用表达「别用它」，两者分开存，取消勾选再勾回来时顺序还在原位。
        """
        order_field, disabled_field, _default, _labels = self._SOURCE_GROUPS[group]
        listing = self._source_lists[group]
        keys: list[str] = []
        disabled: list[str] = []
        for row in range(listing.count()):
            item = listing.item(row)
            key = str(item.data(Qt.UserRole) or "")
            if not key:
                continue
            keys.append(key)
            if item.checkState() != Qt.Checked:
                disabled.append(key)
        setattr(settings, order_field, ",".join(keys))
        setattr(settings, disabled_field, ",".join(disabled))

    def _build_lyrics_card(self) -> Card:
        """歌词卡片：输出方式（外挂 / 内嵌 / 两者）+ 自动剔除广告。"""
        card = Card("歌词")
        self.lyrics_combo = QComboBox()
        for mode in LyricsMode:
            self.lyrics_combo.addItem(mode.value, mode)
        self.lyrics_combo.currentIndexChanged.connect(self._notify)
        card.add_form([("输出方式", self.lyrics_combo)])

        self.clean_lyrics_check = QCheckBox("自动剔除歌词内广告与水印")
        self.clean_lyrics_check.toggled.connect(self._notify)
        card.add_widget(self.clean_lyrics_check)
        return card

    def _build_write_card(self) -> Card:
        """写入与备份卡片：写前备份、备份目录、ID3v2.3 兼容模式。

        备份目录的「…」按钮只固定高度、宽度由最小宽度约束：不同主题的内边距不同，
        写死 32px 宽会把省略号压没（只剩一个点，看着像坏控件）。

        兼容模式默认关：ID3v2.3 + UTF-16 是给车载/老播放器用的，现代播放器读
        ID3v2.4 + UTF-8 更好，无脑开启等于让所有人退化。
        """
        card = Card("写入与备份")

        self.backup_check = QCheckBox("写入前自动备份原文件")
        self.backup_check.toggled.connect(self._notify)
        card.add_widget(self.backup_check)

        backup_row = QHBoxLayout()
        backup_row.setSpacing(6)
        self.backup_dir_edit = QLineEdit()
        self.backup_dir_edit.setPlaceholderText("默认：程序目录下 backup")
        self.backup_dir_edit.editingFinished.connect(self._notify)
        browse = QPushButton("…")
        # 只固定高度，宽度跟主题内边距走；32px 会把「…」压没
        browse.setFixedHeight(34)
        browse.setMinimumWidth(44)
        browse.setObjectName("ghost")
        browse.setCursor(Qt.PointingHandCursor)
        browse.clicked.connect(self._pick_backup_dir)
        backup_row.addWidget(self.backup_dir_edit, 1)
        backup_row.addWidget(browse)
        card.add_layout(backup_row)

        self.compat_check = QCheckBox("兼容模式 · ID3v2.3 + UTF-16")
        self.compat_check.setToolTip("车载/老式播放器读不出标签时开启，Vorbis 系格式不受影响")
        self.compat_check.toggled.connect(self._notify)
        card.add_widget(self.compat_check)
        return card

    def _build_watermark_card(self) -> Card:
        """水印清理卡片：广告后缀、曲目序号、歌名清洗、清空注释、简繁统一、屏蔽词。

        「清空注释」的默认值与说明都写得比较重：注释字段里绝大多数内容是抓轨工具
        塞的推广语，整段清空的收益远大于风险；但它同时会抹掉用户自己写的东西，
        所以必须在 tooltip 里讲明白而不是只靠选项名。

        ``words_edit`` 固定 62px 高：多行文本框放进参数面板必须给固定高度，
        否则它会按内容长度伸缩，整个页签的高度随之跳动。

        卡片标题带 ``theme.WARN`` 色：这一页的开关都会真的改文件内容，
        用警示色和其他「只是配置」的卡片区分开。
        """
        card = Card("水印清理", "", theme.WARN)

        self.watermark_check = QCheckBox("清理站点广告与推广后缀")
        self.watermark_check.toggled.connect(self._notify)
        card.add_widget(self.watermark_check)

        self.strip_number_check = QCheckBox("去除标题开头的曲目序号")
        self.strip_number_check.setToolTip("把「01. 七里香」清洗成「七里香」，序号保留在曲目号字段")
        self.strip_number_check.toggled.connect(self._notify)
        card.add_widget(self.strip_number_check)

        self.clean_title_check = QCheckBox("同时清理歌名/专辑中的水印片段")
        self.clean_title_check.toggled.connect(self._notify)
        card.add_widget(self.clean_title_check)

        self.clear_comment_check = QCheckBox("清空注释字段的全部内容")
        self.clear_comment_check.setToolTip(
            "注释（comment）通常是抓轨/下载工具塞进去的广告或推广，默认整段清空。\n"
            "若想保留自己写进注释的信息，取消此项。"
        )
        self.clear_comment_check.toggled.connect(self._notify)
        card.add_widget(self.clear_comment_check)

        self.unify_script_check = QCheckBox("同目录艺术家名字统一简体（简繁不混搭）")
        self.unify_script_check.setToolTip(
            "MusicBrainz 返回繁体、iTunes/本地多为简体，混写进标签就成了「一张专辑两种写法」。\n"
            "勾选后按目录多数投票，把繁体名字统一成简体；纯繁体曲库保持原样。"
        )
        self.unify_script_check.toggled.connect(self._notify)
        card.add_widget(self.unify_script_check)

        card.add_widget(self._dim_label("自定义屏蔽词（每行一个）"))
        self.words_edit = QPlainTextEdit()
        self.words_edit.setPlaceholderText("例如：某某音乐网\n更多资源请访问")
        self.words_edit.setFixedHeight(62)
        self.words_edit.textChanged.connect(self._notify)
        card.add_widget(self.words_edit)
        return card

    def _build_rename_card(self) -> Card:
        """批量重命名卡片：总开关 + 模板 + 可用变量提示。

        ``placeholderText`` 用 ``DEFAULT_TEMPLATE`` 而不是把默认值填进输入框：
        填进去的话用户分不清「这是我设的」还是「这是默认的」，留空即用默认更好。

        变量提示行写死成 QLabel 而不是做成帮助弹窗：模板是最常改的一项，
        变量表必须一眼可见，多一次点击就多一次猜错。
        """
        card = Card("批量重命名", "", theme.OK)

        self.rename_check = QCheckBox("处理完成后自动重命名")
        self.rename_check.toggled.connect(self._notify)
        card.add_widget(self.rename_check)

        self.template_edit = QLineEdit()
        self.template_edit.setPlaceholderText(DEFAULT_TEMPLATE)
        self.template_edit.editingFinished.connect(self._notify)
        card.add_widget(self.template_edit)

        hint = QLabel(
            "变量：{歌手} {歌名} {专辑} {年份} {流派} {曲目} {碟号} {格式}\n"
            "补零 {曲目:02d}，用 / 建立子文件夹"
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        card.add_widget(hint)
        return card

    def _build_scan_card(self) -> Card:
        """扫描与过滤卡片：递归、最短时长、分轨格式、预间隙处理。

        最短时长上限 3600 秒：再长的单曲极少，给个无上限的 SpinBox 反而让
        用户能一路滚到 99999。

        分轨格式两项都带体积说明（约原盘 60% / 与原盘相近）：只写 FLAC/WAV
        用户不知道差在哪，而这是要落盘占空间的选项。

        预间隙选项默认「归入前一轨」：这是 EAC 与 CUE 的行业惯例，
        按下一轨 INDEX 00 截止是更"学术"的做法，不适合当默认。
        """
        card = Card("扫描与过滤", "", theme.CYAN)

        self.recursive_check = QCheckBox("递归扫描子文件夹")
        self.recursive_check.toggled.connect(self._notify)
        card.add_widget(self.recursive_check)

        self.min_duration_spin = QSpinBox()
        self.min_duration_spin.setRange(0, 3600)
        self.min_duration_spin.setSuffix(" 秒")
        self.min_duration_spin.setToolTip(
            "低于该时长的音频直接跳过，用于过滤短视频 BGM / 广告音频"
        )
        self.min_duration_spin.valueChanged.connect(self._notify)
        card.add_form([("最短时长", self.min_duration_spin)])

        self.split_format_combo = QComboBox()
        self.split_format_combo.addItem("FLAC（无损压缩，约原盘 60%）", "flac")
        self.split_format_combo.addItem("WAV（无压缩，体积与原盘相近）", "wav")
        self.split_format_combo.setToolTip(
            "分轨导出的文件格式。\n"
            "FLAC：无损压缩，体积约为原盘的 60%，主流播放器都认；\n"
            "WAV：无压缩 PCM，体积与原盘基本一致；位深跟随源文件\n"
            "（24bit 源出 24bit，不会降成 16bit）。"
        )
        self.split_format_combo.currentIndexChanged.connect(self._notify)
        card.add_form([("分轨格式", self.split_format_combo)])

        self.trim_pregap_check = QCheckBox("分轨在下一轨 INDEX 00 处截止")
        self.trim_pregap_check.setToolTip(
            "勾选：每轨输出到下一轨预间隙起点（INDEX 00），去掉轨尾约 2 秒的静音预间隙；\n"
            "若预间隙里检测到真实音频（隐藏曲/尾奏），会自动保留，不会裁掉内容。\n"
            "取消：按 EAC/CUE 习惯，把预间隙归入前一轨（默认）"
        )
        self.trim_pregap_check.toggled.connect(self._notify)
        card.add_widget(self.trim_pregap_check)
        return card

    def _build_dedup_card(self) -> Card:
        """一键去重的参数卡片。

        只暴露「阈值三档 + 保留策略」这类**有语义的选择**，隐藏段数/段秒这类纯
        调参数字（PRD Q6 定稿：普通用户不该看到 0.92 这种数字）。段数与段秒仍
        保存进 Settings，让高级用户能改 config.json，只是不在界面里摆出来。
        """
        card = Card(
            i18n.tr("dedup_settings_title"),
            i18n.tr("dedup_settings_hint"),
            theme.CYAN,
        )

        self.dedup_preset_combo = QComboBox()
        # userData 是阈值本身；载入时按数值反查，手改 config.json 的 0.90 也不会丢
        self.dedup_preset_combo.addItem(i18n.tr("dedup_preset_loose"), 0.88)
        self.dedup_preset_combo.addItem(i18n.tr("dedup_preset_standard"), 0.92)
        self.dedup_preset_combo.addItem(i18n.tr("dedup_preset_strict"), 0.96)
        self.dedup_preset_combo.setToolTip(
            "宽松会多报候选（每档都要人工看一遍）；严格只报几乎确定的"
        )
        self.dedup_preset_combo.currentIndexChanged.connect(self._notify)
        card.add_form([(i18n.tr("dedup_preset"), self.dedup_preset_combo)])

        self.dedup_keep_combo = QComboBox()
        self.dedup_keep_combo.addItem(i18n.tr("dedup_rule_quality"), "quality")
        self.dedup_keep_combo.addItem(i18n.tr("dedup_rule_space"), "space")
        self.dedup_keep_combo.addItem(i18n.tr("dedup_rule_path"), "path")
        self.dedup_keep_combo.setToolTip(
            "组内建议保留哪一个：音质 / 体积小 / 目录浅"
        )
        self.dedup_keep_combo.currentIndexChanged.connect(self._notify)
        card.add_form([(i18n.tr("dedup_keep_rule"), self.dedup_keep_combo)])

        self.dedup_cross_format_check = QCheckBox(i18n.tr("dedup_cross_format"))
        self.dedup_cross_format_check.toggled.connect(self._notify)
        card.add_widget(self.dedup_cross_format_check)

        self.dedup_suspect_check = QCheckBox(i18n.tr("dedup_include_suspect"))
        self.dedup_suspect_check.setToolTip(
            "「疑似副本」只看文件名是否相近，同专辑的「01 序曲 / 02 序曲」也会被列出，"
            "默认不显示。打开后它们仍然默认不勾选。"
        )
        self.dedup_suspect_check.toggled.connect(self._notify)
        card.add_widget(self.dedup_suspect_check)

        # D0 档：最强证据（同一录音跨码率也能命中），但慢且有外部依赖。
        # 缺 fpcalc 或缺 API Key 时**置灰**而不是允许勾选后再报错：
        # 让用户勾上一个注定跑不起来的选项，是最容易招骂的设计。
        self.dedup_acoustid_check = QCheckBox(i18n.tr("dedup_include_acoustid"))
        self.dedup_acoustid_check.toggled.connect(self._notify)
        card.add_widget(self.dedup_acoustid_check)
        self._sync_acoustid_availability()

        # 高级参数：默认折叠在一个不起眼的行里，避免干扰
        self.dedup_segments_spin = QSpinBox()
        self.dedup_segments_spin.setRange(1, 5)
        self.dedup_segments_spin.setToolTip(
            "采样几个片段做指纹；段数越多越稳、越慢。1 段时相似度不再取中位数"
        )
        self.dedup_segments_spin.valueChanged.connect(self._notify)
        self.dedup_seg_seconds_spin = QSpinBox()
        self.dedup_seg_seconds_spin.setRange(5, 60)
        self.dedup_seg_seconds_spin.setSuffix(" 秒")
        self.dedup_seg_seconds_spin.setToolTip("每个片段解码多少秒；越大越稳、越慢")
        self.dedup_seg_seconds_spin.valueChanged.connect(self._notify)
        card.add_form(
            [
                (i18n.tr("dedup_segments"), self.dedup_segments_spin),
                (i18n.tr("dedup_seg_seconds"), self.dedup_seg_seconds_spin),
            ]
        )
        return card

    def _build_appearance_card(self) -> Card:
        """字体与外观卡片：界面字体、数据字体、字号三档（实际四档）。

        字体项在 userData 里存 ``choice.id``，显示文本拼了字体分类：用户不知道
        「思源黑体」是黑体还是宋体，直接标出来省一次试错。

        不含中文字形的字体在 tooltip 里**明说不含中文**并写明回退目标：不说的话
        用户选了发现中文全变成另一种字体，会以为是 bug。

        字号四档（90/100/110/125）而不是连续滑块：缩放值差 2% 根本看不出来，
        离散档位反而好选也不会出现奇怪的中间值。
        """
        card = Card("字体与外观", "随包开源字体", theme.CYAN)

        self.ui_font_combo = QComboBox()
        for index, choice in enumerate(fonts.UI_CHOICES):
            self.ui_font_combo.addItem(f"{choice.name} · {choice.category}", choice.id)
            tip = f"{choice.name}（{choice.license}）"
            if not choice.cjk:
                tip += i18n.tr_text("\n不含中文字形：中文自动回退到 Noto Sans SC")
            self.ui_font_combo.setItemData(index, tip, Qt.ToolTipRole)
        self.ui_font_combo.currentIndexChanged.connect(self._on_appearance_changed)

        self.mono_font_combo = QComboBox()
        for choice in fonts.MONO_CHOICES:
            self.mono_font_combo.addItem(choice.name, choice.id)
        self.mono_font_combo.currentIndexChanged.connect(self._on_appearance_changed)

        self.font_scale_combo = QComboBox()
        for label, value in (("90%", 0.9), ("100%", 1.0), ("110%", 1.1), ("125%", 1.25)):
            self.font_scale_combo.addItem(label, value)
        self.font_scale_combo.currentIndexChanged.connect(self._on_appearance_changed)

        card.add_form(
            [
                ("界面字体", self.ui_font_combo),
                ("数据字体", self.mono_font_combo),
                ("字号", self.font_scale_combo),
            ]
        )
        return card

    def _appearance_values(self) -> tuple[str, str, float]:
        """读出（界面字体 id、数据字体 id、字号）三元组。

        ``currentData()`` 可能是 ``None``（下拉为空或还没载入），三个值各自
        兜底到默认：任一缺失都不该让整个预览信号失败。

        ``float()`` 外面包 ``try``：userData 是手工放进 QVariant 的，
        被外部代码改过之后可能是字符串，直接转会抛 ValueError 把预览打断。
        """
        ui_id = self.ui_font_combo.currentData() or fonts.DEFAULT_UI
        mono_id = self.mono_font_combo.currentData() or fonts.DEFAULT_MONO
        try:
            scale = float(self.font_scale_combo.currentData() or 1.0)
        except (TypeError, ValueError):
            scale = 1.0
        return str(ui_id), str(mono_id), scale

    def _on_appearance_changed(self, *_) -> None:
        """字体/字号变化：发即时预览信号，同时标脏。

        ``_loading`` 守卫必须最先判断：``load_from`` 会逐个 ``setCurrentIndex``，
        每次都会触发本槽，不拦住就会在载入时反复重配字体（肉眼可见的闪烁）。
        """
        if not self._loading:
            self.appearancePreviewChanged.emit(*self._appearance_values())
            self._notify()

    def _build_ui_card(self) -> Card:
        """界面与清理卡片：关闭行为、清理是否含疑似、是否生成文件夹封面。"""
        card = Card("界面与清理", "", theme.PURPLE)

        # 关闭窗口行为：托盘（默认，音乐继续）/ 直接退出（完整清理）
        self.close_action_combo = QComboBox()
        for key, label in (
            ("tray", "ui_close_tray"),
            ("quit", "ui_close_quit"),
        ):
            self.close_action_combo.addItem(i18n.tr(label), key)
        self.close_action_combo.setToolTip(i18n.tr("ui_close_action"))
        self.close_action_combo.currentIndexChanged.connect(self._notify)
        card.add_form([(i18n.tr("ui_close_action"), self.close_action_combo)])

        self.suspect_check = QCheckBox("清理时包含「疑似」项")
        self.suspect_check.setToolTip(
            "勾选：连「疑似假无损 / 疑似升频 / 疑似升位深」一起清理\n"
            "取消：只清理明确判定为假无损的文件（更保守）"
        )
        self.suspect_check.toggled.connect(self._notify)
        card.add_widget(self.suspect_check)

        self.cover_check = QCheckBox("每个文件夹生成封面")
        self.cover_check.setToolTip(
            "处理完成后，为每个文件夹写入一张 cover 图：\n"
            "专辑封面优先，匹配不到时用歌手照片兜底"
        )
        self.cover_check.toggled.connect(self._notify)
        card.add_widget(self.cover_check)

        hint = QLabel("判定只在本地做频谱分析，不会上传任何音频。")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        card.add_widget(hint)
        return card

    # ------------------------------------------------------------ 播放页（v1.6）

    def _build_output_card(self) -> Card:
        """输出设备卡片：后端、设备、三档输出模式、回退策略、能力矩阵、DoP。

        这是全项目最复杂的一张卡片，几个设计决定值得记下来：

        **后端键写英文**（wasapi / directsound / mme / wdmks / asio）且与
        ``Settings.playback_output_backend`` 严格一致 —— 写中文或枚举名会在
        存档/读档时对不上，表现为「重启后总是回到 MME」。

        **ASIO 不在构建里时置灰而不是隐藏**：置灰 + tooltip 说明「当前构建不含
        ASIO」，用户知道「有这个功能但没编进来」；隐藏会让人以为程序不支持 ASIO。

        **三档模式用单选组而不是一个复选框**：独占有两档，严格档还要求整数通路
        与 DSP 全旁路，「开了独占就能用」是两件事（见独占输出设计文档 §4.1）。

        **``exclusive_check`` 是隐藏的布尔镜像**：v1.6 的调用方与测试都还在用
        ``setChecked(True)`` 表示选独占，留着它能避免一大片改动，但必须
        ``setVisible(False)``，否则面板上会出现两套互相打架的独占开关。

        **能力矩阵默认 ``setVisible(False)``**：零出声探测要开流，代价不小，
        只在用户真的选了独占档时才探一次。
        """
        card = Card("输出设备", "输出后端与设备", theme.CYAN)

        self.device_combo = QComboBox()
        self.device_combo.setMinimumWidth(200)
        self.device_combo.setToolTip(i18n.tr("dev_hint_device_scoped"))
        self.device_combo.currentIndexChanged.connect(self._on_device_changed)

        self.backend_combo = QComboBox()
        # 后端键与 Settings 里存的值严格一致（不要写中文或枚举名）
        for key, label, hint in (
            ("wasapi", "WASAPI", "dev_hint_wasapi"),
            ("directsound", "DirectSound", "dev_hint_directsound"),
            ("mme", "MME", "dev_hint_mme"),
            ("wdmks", "WDM-KS", "dev_hint_wdmks"),
            ("asio", i18n.tr("dev_hint_asio"), "dev_hint_asio_missing"),
        ):
            self.backend_combo.addItem(i18n.tr_text(label), key)
            index = self.backend_combo.count() - 1
            self.backend_combo.setItemData(index, i18n.tr(hint), Qt.ToolTipRole)
            if key == "asio" and not player_devices.backend_present("asio"):
                # 当前 PortAudio 构建不含 ASIO：**置灰 + 说明**，不做 DLL 替换（Q5）
                model_item = self.backend_combo.model().item(index)
                if model_item is not None:
                    model_item.setEnabled(False)
        self.backend_combo.currentIndexChanged.connect(self._on_backend_changed)

        self.backend_hint = QLabel("")
        self.backend_hint.setObjectName("hint")
        self.backend_hint.setWordWrap(True)

        # ASIO 专用说明行：选中 ASIO 时**取代**三档模式单选（见 _apply_asio_state）。
        # 为什么不直接禁用三档：「禁用」与「不存在」对用户是两件事——ASIO 驱动
        # 只有独占这一种语义，摆三个灰按钮只会让人以为缺了功能。
        self.asio_note = QLabel(i18n.tr("dev_asio_mode_note"))
        self.asio_note.setObjectName("hint")
        self.asio_note.setWordWrap(True)
        self.asio_note.setVisible(False)

        # ---- 输出模式：三选一（v1.7）----
        # 为什么不是一个复选框：独占有两档，严格档要求整数通路、DSP 全旁路，
        # 与"开了独占就能用"是两件事（见 docs/1.7-独占输出设计.md §4.1）。
        self.mode_group = QButtonGroup(self)
        self.mode_shared = QRadioButton(i18n.tr("dev_mode_shared"))
        self.mode_exclusive = QRadioButton(i18n.tr("dev_mode_exclusive"))
        self.mode_strict = QRadioButton(i18n.tr("dev_mode_exclusive_strict"))
        self.mode_strict.setToolTip(i18n.tr("dev_mode_strict_hint"))
        for index, button in enumerate(
            (self.mode_shared, self.mode_exclusive, self.mode_strict)
        ):
            self.mode_group.addButton(button, index)
            button.toggled.connect(self._on_output_mode_changed)
        self.mode_row = QWidget()
        mode_layout = QHBoxLayout(self.mode_row)
        mode_layout.setContentsMargins(0, 0, 0, 0)
        mode_layout.setSpacing(12)
        for button in (self.mode_shared, self.mode_exclusive, self.mode_strict):
            mode_layout.addWidget(button)
        mode_layout.addStretch(1)
        self.mode_status = QLabel("")
        self.mode_status.setObjectName("hint")
        mode_layout.addWidget(self.mode_status)

        # 兼容 v1.6 的旧用例/调用方：隐藏的布尔镜像，setChecked(True) == 选「独占」
        self.exclusive_check = QCheckBox("独占输出")
        self.exclusive_check.setVisible(False)
        self.exclusive_check.toggled.connect(self._on_exclusive_changed)

        self.exclusive_hint = QLabel(
            "独占会抢占其他应用的声音（会议软件、浏览器会突然没声）；"
            "停止或暂停即释放设备（可在下方关闭「暂停即释放」）。"
        )
        self.exclusive_hint.setObjectName("hint")
        self.exclusive_hint.setWordWrap(True)
        self.exclusive_hint.setVisible(False)

        self.fallback_combo = QComboBox()
        for key, label in (
            ("auto", "自动回退共享（信号路径留痕）"),
            ("ask", "每次询问"),
            ("never", "不回退，直接报错"),
        ):
            self.fallback_combo.addItem(i18n.tr_text(label), key)
        self.fallback_combo.setToolTip(
            "独占不可用时怎么办。auto 也会在信号路径与日志里写明降级原因，不静默。"
        )
        self.fallback_combo.currentIndexChanged.connect(self._notify)

        self.release_on_pause_check = QCheckBox("暂停时释放设备（推荐）")
        self.release_on_pause_check.setToolTip(
            "关闭：暂停仍占着设备（恢复更快，约 +100 ms 差异）；"
            "开启：暂停即让出设备，浏览器/会议软件马上能出声"
        )
        self.release_on_pause_check.toggled.connect(self._notify)

        # ---- 设备能力矩阵（零出声探测）----
        self.capability_disclaimer = QLabel(i18n.tr("dev_cap_disclaimer"))
        self.capability_disclaimer.setObjectName("hint")
        self.capability_disclaimer.setWordWrap(True)

        self.capability_box = QWidget()
        capability_layout = QVBoxLayout(self.capability_box)
        capability_layout.setContentsMargins(0, 6, 0, 0)
        capability_layout.setSpacing(6)
        self.capability_title = QLabel(i18n.tr("dev_cap_title"))
        self.capability_title.setObjectName("hint")
        capability_layout.addWidget(self.capability_title)
        self.capability_table = QTableWidget(0, 4)
        self.capability_table.setHorizontalHeaderLabels(
            [
                i18n.tr("dev_cap_rate"),
                i18n.tr("dev_cap_shared"),
                i18n.tr("dev_cap_exclusive"),
                i18n.tr("dev_cap_strict"),
            ]
        )
        self.capability_table.verticalHeader().setVisible(False)
        self.capability_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.capability_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.capability_table.setMaximumHeight(150)
        self.capability_table.horizontalHeader().setStretchLastSection(True)
        capability_layout.addWidget(self.capability_table)
        button_row = QHBoxLayout()
        button_row.setSpacing(8)
        self.probe_button = QPushButton(i18n.tr("dev_probe_again"))
        self.probe_button.setObjectName("ghost")
        # clicked(bool) 会带一个 checked 参数；这里必须用 lambda 吸收掉，
        # 否则那个 False 会被当成 force=False，用户点「重新探测」反而不重探。
        self.probe_button.clicked.connect(lambda: self._refresh_capability(force=True))
        self.test_button = QPushButton(i18n.tr("dev_test_device"))
        self.test_button.setObjectName("ghost")
        self.test_button.clicked.connect(self._test_device)
        button_row.addWidget(self.probe_button)
        button_row.addWidget(self.test_button)
        button_row.addStretch(1)
        capability_layout.addLayout(button_row)
        self.capability_hint = QLabel("")
        self.capability_hint.setObjectName("hint")
        self.capability_hint.setWordWrap(True)
        capability_layout.addWidget(self.capability_hint)
        capability_layout.addWidget(self.capability_disclaimer)
        self.capability_box.setVisible(False)

        self.follow_rate_check = QCheckBox("采样率跟随源文件")
        self.follow_rate_check.setToolTip(
            "开启：按源文件采样率开流，避免重采样；设备不支持时自动回退并在信号路径标注"
        )
        self.follow_rate_check.toggled.connect(self._notify)

        card.add_form(
            [
                ("输出后端", self.backend_combo),
                ("输出设备", self.device_combo),
            ]
        )
        card.add_widget(self.backend_hint)
        card.add_widget(self.asio_note)
        card.add_widget(self.mode_row)
        card.add_widget(self.exclusive_check)
        card.add_widget(self.exclusive_hint)
        card.add_widget(self.fallback_combo)
        card.add_widget(self.release_on_pause_check)
        card.add_widget(self.capability_box)
        card.add_widget(self.follow_rate_check)
        return card

    def _build_buffer_card(self) -> Card:
        """缓冲与解码卡片：缓冲时长、DSD→PCM 采样率、整数通路、DoP 直出。

        缓冲下限 40 ms 与 ``core.config`` 的注释、引擎侧钳制值三处一致：
        再深只是变钝，再浅必然欠载爆音。三个地方改动必须同步。

        DSD→PCM 只给 88.2 / 176.4 / 352.8 kHz 三档：这些是 44.1k 家族的整数倍频，
        DSD64 换过来不需要额外插值；给 48k 家族会让整条链路多一次重采样。

        DoP 开关默认 ``setEnabled(False)``：直出能力取决于「载体率能不能真开出来」，
        只有引擎侧探测才知道。一个"勾了没效果"的开关比没有开关更糟，
        点亮由 ``set_dop_available(True)`` 负责。
        """
        card = Card("缓冲与解码", "延迟与 CPU 的折中", theme.PURPLE)

        self.buffer_spin = QSpinBox()
        # 下限 40 ms 与产品定稿一致（config 的 playback_buffer_ms 注释 +
        # 引擎侧钳制都用这个值）：再深就只是变钝，再浅必然欠载爆音
        self.buffer_spin.setRange(40, 500)
        self.buffer_spin.setSingleStep(10)
        self.buffer_spin.setSuffix(" ms")
        self.buffer_spin.setToolTip(
            "缓冲越深越稳（不容易爆音），但拖动进度条与按钮响应会变钝；"
            "官方建议 40 ms 起，机械硬盘或网络盘建议 80 ms 以上"
        )
        self.buffer_spin.valueChanged.connect(self._notify)

        self.dsd_rate_combo = QComboBox()
        for rate in (88200, 176400, 352800):
            self.dsd_rate_combo.addItem(f"{rate / 1000:g} kHz", rate)
        self.dsd_rate_combo.setToolTip(
            "DSD 只做 DSD→PCM 转换，不升频到 DSD。176.4 kHz 是默认值（DSD64/128 倍频）"
        )
        self.dsd_rate_combo.currentIndexChanged.connect(self._notify)

        self.int_pipeline_check = QCheckBox("优先整数通路")
        self.int_pipeline_check.setToolTip(
            "音量旁路且无 DSP 时用整数样本直通；开启后 DSP 与软件音量不可用"
        )
        self.int_pipeline_check.toggled.connect(self._notify)
        self.int_pipeline_hint = QLabel(
            "开启后 DSP 与软件音量不可用（信号路径会标注「整数通路不可用」）。"
        )
        self.int_pipeline_hint.setObjectName("hint")
        self.int_pipeline_hint.setWordWrap(True)

        # ---- DSD 直出（DoP，v1.8.1）----
        # 直出能力取决于「载体率能不能真开出来」，只有引擎侧探测知道，所以默认
        # 置灰并写明会回退 PCM：引擎确认可用后由 ``set_dop_available(True)`` 点亮。
        # 一个"勾了没效果"的开关比没有开关更糟（用户会以为程序坏了）。
        self.dop_check = QCheckBox(i18n.tr("dev_dop_switch"))
        self.dop_check.setToolTip(i18n.tr("dev_dop_fallback"))
        self.dop_check.setEnabled(False)
        self.dop_check.toggled.connect(self._notify)

        card.add_form(
            [
                ("缓冲大小", self.buffer_spin),
                ("DSD→PCM 采样率", self.dsd_rate_combo),
            ]
        )
        card.add_widget(self.int_pipeline_check)
        card.add_widget(self.int_pipeline_hint)
        card.add_widget(self.dop_check)
        return card

    def _build_playback_card(self) -> Card:
        """播放行为卡片：恢复上次队列、播放时自动抓歌词。"""
        card = Card("播放行为", "启动与恢复", theme.OK)

        self.restore_session_check = QCheckBox("启动时恢复上次的队列与位置")
        self.restore_session_check.setToolTip(
            "只恢复队列与位置，不会自动播放；关掉后每次启动都是空队列"
        )
        self.restore_session_check.toggled.connect(self._notify)
        card.add_widget(self.restore_session_check)

        self.auto_lyrics_check = QCheckBox("播放时自动匹配歌词（网易云 / QQ / LRCLIB）")
        self.auto_lyrics_check.setToolTip(
            "换歌后自动联网抓取歌词（单次文本请求，不上传音频、不写盘）；"
            "关掉后仍可在歌词栏右键手动匹配"
        )
        self.auto_lyrics_check.toggled.connect(self._notify)
        card.add_widget(self.auto_lyrics_check)

        hint = QLabel(
            "播放相关设置会立即生效，不需要重启；参数面板底部的「保存参数」负责落盘。"
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        card.add_widget(hint)
        return card

    def _build_library_card(self) -> Card:
        """曲库卡片：启动自动载入、启用最近播放排序。"""
        card = Card("曲库", "启动时自动载入", theme.ACCENT)

        self.autoload_check = QCheckBox("启动时自动载入上次的曲库")
        self.autoload_check.toggled.connect(self._notify)
        card.add_widget(self.autoload_check)

        self.recent_sort_check = QCheckBox("启用「最近播放」排序")
        self.recent_sort_check.toggled.connect(self._notify)
        card.add_widget(self.recent_sort_check)
        return card

    def set_output_devices(self, devices, *, scoped: bool = False) -> None:
        """刷新输出设备下拉（设备枚举在 ``PlayerBridge`` 里，本面板不 import player）。

        Args:
            devices: ``PlayerBridge.list_output_devices()`` 的字典列表。
            scoped: ``True`` 表示列表已按当前后端过滤，显示纯设备名；后端前缀
                （``MME · xxx``）在同一后端里是冗余的，反而让列表看起来翻倍。
                ``False`` 保持旧行为（全量列表带前缀），兼容既有调用方/测试。

        ASIO 特例（v1.8.2）：ASIO **没有「系统默认设备」概念**——PortAudio 会把
        ASIO hostapi 的默认项映射到第一台 ASIO 设备，再摆一个「系统默认设备」
        占位项只会误导（选它实际听到的还是那台 ASIO 设备）。所以 ASIO 下直接
        列出实际设备；一台都没有时置灰并显示「无可用 ASIO 设备」。
        """
        current = self.device_combo.currentData()
        if current is None:
            current = getattr(self.settings, "playback_device", "") or ""
        # 记下每台设备上报的声道数：下拉只存名字，但「这台设备只吃 N 声道」
        # 这件事必须在选设备时就能提示（见 _update_device_hint）。
        self._device_channels = {
            str(entry.get("name") or ""): int(entry.get("channels") or 0)
            for entry in (devices or [])
            if isinstance(entry, dict) and entry.get("name")
        }
        asio = self._current_backend_key() == "asio"
        entries = [
            entry for entry in (devices or [])
            if isinstance(entry, dict) and entry.get("name")
        ]
        self._loading = True
        try:
            self.device_combo.clear()
            if asio:
                if not entries:
                    # 没有可用 ASIO 设备：置灰 + 说明（让用户知道不是"没加载"）
                    self.device_combo.addItem(i18n.tr("dev_asio_no_device"), "")
                    self.device_combo.setEnabled(False)
                else:
                    self.device_combo.setEnabled(True)
                    for entry in entries:
                        name = str(entry.get("name") or "")
                        label = name if scoped else str(entry.get("label") or name)
                        self.device_combo.addItem(label, name)
            else:
                self.device_combo.setEnabled(True)
                self.device_combo.addItem(i18n.tr_text("系统默认设备"), "")
                for entry in entries:
                    name = str(entry.get("name") or "")
                    label = name if scoped else str(entry.get("label") or name)
                    self.device_combo.addItem(label, name)
            index = self.device_combo.findData(current)
            self.device_combo.setCurrentIndex(index if index >= 0 else 0)
            self._update_device_hint()
        finally:
            self._loading = False

    def _update_device_hint(self) -> None:
        """设备 tooltip：WASAPI 下的多声道设备只吃原生声道数（v1.8 实测）。

        例：本机「扬声器 (Strix 7.1)」在 WASAPI 上报 8 声道，2 声道共享/独占
        一律开不了流；同一设备在 MME / DirectSound 下 2 声道完全正常。
        这种设备选中的瞬间就该被提示，而不是等用户点播放后去读一整行
        「在上述候选下都打不开」——那句话虽然准确，但出现得太晚了。
        """
        base = i18n.tr("dev_hint_device_scoped")
        if self._current_backend_key() == "wasapi":
            name = str(self.device_combo.currentData() or "")
            channels = int(getattr(self, "_device_channels", {}).get(name, 0) or 0)
            if channels > 2:
                base = base + "\n\n" + i18n.tr_format(
                    "dev_hint_multichannel", channels=channels, source=2
                )
        self.device_combo.setToolTip(base)

    def _current_backend_key(self) -> str:
        """当前选中的输出后端键（缺省 mme）。

        ``mme`` 作为兜底而不是空串：空串会让引擎拿不到 hostapi 而退回它自己的
        默认值，与面板上显示的后端不一致。
        """
        return str(self.backend_combo.currentData() or "mme")

    def _on_device_changed(self, _index: int) -> None:
        """换设备：能力矩阵要跟着重探（严格项可能从可用变不可用，反之亦然）。"""
        if not self._loading:
            self._clear_sticky_notice()   # E11：用户换了设备，旧设备的降级说明不再适用
        self._update_device_hint()
        # 用 isHidden() 而不是 isVisible()：面板未 show() 时（离屏测试、构造期）
        # isVisible() 恒为 False，会让能力刷新整段失效。
        if not self._loading and not self.capability_box.isHidden():
            self._refresh_capability()
        # 换了设备 → DoP 载体能力可能整个反转（8 声道环绕通常打不开 176.4k）
        self.dopCapabilityRefreshRequested.emit()
        self._notify()

    def _on_backend_changed(self, _index: int) -> None:
        """切换输出后端：换设备表、重算模式约束与 DoP 能力。

        设备表必须跟着换：同一台物理设备在每个 hostapi 下各占一条记录，
        后端变了设备下拉里还是旧 hostapi 的条目，选中后引擎会拿别人的设备名去开流。
        主窗口是设备的唯一持有者，这里只发键（``outputDeviceRefreshRequested``）。

        ASIO 走单独分支：它不是「不支持独占」，而是天生只有独占一种语义，
        所以隐藏三档单选框、换一行说明；而**非 WASAPI 退回共享**是另一回事 ——
        WASAPI 之外的后端没有真正的独占实现，留着独占档只会让用户勾了却没效果。

        ``_loading`` 里只更新提示文本、不发信号：``load_from`` 期间重建信号会
        让主窗口在面板还没填完时就去枚举设备，白白多做一遍。
        """
        key = self._current_backend_key()
        self.backend_hint.setText(i18n.tr(f"dev_hint_{key}"))
        # 后端一变，「WASAPI 多声道设备吃不开 2 声道」这条提示的前提也变了
        self._update_device_hint()
        if not self._loading:
            self._clear_sticky_notice()   # E11：用户换了后端，旧后端的降级说明不再适用
            # 同一物理设备在每个 hostapi 下各占一条：后端一变，设备表必须跟着换。
            # 主窗口是设备的唯一持有者，这里只发键，由它过滤后回填下拉。
            self.outputDeviceRefreshRequested.emit(key)
            mode = self._current_output_mode()
            # ASIO：驱动独占，三档模式没有意义 → 隐藏单选框、换一行说明。
            # 必须与「非 WASAPI 就退回共享」分开处理：ASIO 不是"不支持独占"，
            # 它天生就是独占，退回共享才是错的。
            if key == "asio":
                self._apply_asio_state()
            else:
                self._apply_mode_constraints(mode)
                if key != "wasapi" and mode.is_exclusive:
                    self._set_output_mode(OutputMode.SHARED)
                    self.capability_box.setVisible(False)
                elif not self.capability_box.isHidden():
                    self._refresh_capability()
                self._apply_asio_state()
            # 换后端 → 共享/独占语义变了，DoP 可用性跟着变（共享必然不可直出）
            self.dopCapabilityRefreshRequested.emit()
        self._notify()

    # ------------------------------------------------------------ 输出模式（v1.7）

    def _current_output_mode(self) -> OutputMode:
        """面板上的三选一 → ``OutputMode``。"""
        if self.mode_strict.isChecked():
            return OutputMode.EXCLUSIVE_STRICT
        if self.mode_exclusive.isChecked():
            return OutputMode.EXCLUSIVE
        return OutputMode.SHARED

    def _set_output_mode(self, mode: OutputMode) -> None:
        """设置三选一（不触发探测，避免 load_from 期间反复扫设备）。"""
        button = {
            OutputMode.SHARED: self.mode_shared,
            OutputMode.EXCLUSIVE: self.mode_exclusive,
            OutputMode.EXCLUSIVE_STRICT: self.mode_strict,
        }[mode]
        if not button.isChecked():
            button.setChecked(True)

    def _on_exclusive_changed(self, checked: bool) -> None:
        """v1.6 布尔镜像的槽：``True`` 等价于选「宽松独占」。"""
        if self._loading:
            return
        if checked and self._current_output_mode() is OutputMode.SHARED:
            self._set_output_mode(OutputMode.EXCLUSIVE)

    def _on_output_mode_changed(self, _checked: bool = False) -> None:
        """模式切换：联动严格模式的强制项、能力矩阵与提示。"""
        if self._loading:
            return
        # E11：内部自动降级不算"用户切模式"，不能把刚写下的降级说明清掉
        if not self._auto_downgrading:
            self._clear_sticky_notice()
        mode = self._current_output_mode()
        self.exclusive_hint.setVisible(mode.is_exclusive)
        self.exclusive_check.blockSignals(True)
        self.exclusive_check.setChecked(mode.is_exclusive)
        self.exclusive_check.blockSignals(False)
        self._apply_mode_constraints(mode)
        self._update_mode_status()
        self.capability_box.setVisible(mode.is_exclusive)
        if mode.is_exclusive:
            self._refresh_capability()
        self._notify()

    # ------------------------------------------------------------ 提示（sticky）
    # E11：strict 被自动降级后，那条说明必须一直留在能力提示里。此前
    # _apply_capability_to_controls 先写"已降级"，随后 _refresh_capability 的
    # "解锁了 96k/192k" 摘要把它覆盖，用户完全不知道自己的严格档被改掉了。
    def _set_capability_hint(self, text: str) -> None:
        """所有能力提示的统一出口：sticky 说明永远置顶，不被常规摘要冲掉。"""
        self._last_base_hint = text
        if self._sticky_notice:
            text = f"{self._sticky_notice}\n{text}" if text else self._sticky_notice
        self.capability_hint.setText(text)

    def _clear_sticky_notice(self) -> None:
        """只有用户主动切模式/换设备/换后端才清除 sticky 说明。"""
        if not self._sticky_notice:
            return
        self._sticky_notice = ""
        self.capability_hint.setText(self._last_base_hint)

    # ------------------------------------------------------------ ASIO / DoP（v1.8.1）

    def _apply_asio_state(self) -> None:
        """按当前后端切换「三档模式」与「ASIO 说明行」的可见性。

        ASIO 驱动只有独占一种语义：摆三个单选按钮（其中两个永远灰着）会让用户
        以为功能缺失，所以整行隐藏、改一行说明；同时把模式钉在「独占」——
        否则 settings 里会留下 "shared"，信号路径又得解释一次"为什么 ASIO
        却写着共享"，而那正是最没必要的解释。
        """
        asio = self._current_backend_key() == "asio"
        self.mode_row.setVisible(not asio)
        self.asio_note.setVisible(asio)
        if asio:
            self._set_output_mode(OutputMode.EXCLUSIVE)
            self.capability_box.setVisible(False)
            self.exclusive_hint.setVisible(False)
        else:
            self.exclusive_hint.setVisible(self._current_output_mode().is_exclusive)

    def set_asio_state(self, enabled: bool, reason: str = "") -> None:
        """ASIO 项可用性（PortAudio 有 ASIO 构建 **且** 至少一台 ASIO 驱动）。

        不可用时置灰**并写明原因**（``dev_asio_unavailable``：SD_ENABLE_ASIO
        没生效）。这不是把功能藏起来：用户唯一能做的动作就是"重启程序让环境
        变量生效"，把那句话说出来才算给了下一步。

        Args:
            reason: 不可用的具体原因（``dev_asio_switched_off`` /
                ``dev_asio_load_failed``）。两种原因的修法完全不同 ——
                "自己用 --no-asio 关的"只要去掉参数重启，"包体缺 DLL"换多少
                次重启都没用，所以不能合并成一句笼统的"不可用"。
        """
        index = self.backend_combo.findData("asio")
        if index < 0:
            return
        model_item = self.backend_combo.model().item(index)
        if model_item is not None:
            model_item.setEnabled(bool(enabled))
        if enabled:
            self.backend_combo.setItemData(
                index, i18n.tr("dev_hint_asio"), Qt.ToolTipRole
            )
            return
        reason_text = str(reason or "").strip() or i18n.tr("dev_asio_unavailable")
        self.backend_combo.setItemData(
            index,
            f"{reason_text}\n{i18n.tr('dev_hint_asio')}",
            Qt.ToolTipRole,
        )
        if self._current_backend_key() == "asio":
            # 已选 ASIO 但当前环境用不了：退回 MME（默认后端）。
            # 顺序有讲究 —— setCurrentIndex 会触发 _on_backend_changed 把提示
            # 改写成 dev_hint_mme，所以那句原因必须**之后**再写。
            self.backend_combo.setCurrentIndex(
                max(0, self.backend_combo.findData("mme"))
            )
            self.backend_hint.setText(reason_text)

    def set_dop_available(self, available: bool, reason: str = "") -> None:
        """DoP 直出开关的可用性（载体率探测结果由引擎侧给出）。

        ``available=False`` 时复选框置灰并写明"会回退 PCM" —— 宁可先说明，
        也不给一个「勾了没效果」的开关（那等于骗用户去点）。
        """
        self.dop_check.setEnabled(bool(available))
        tip = i18n.tr("dev_dop_switch")
        if available:
            self.dop_check.setToolTip(tip)
            return
        self.dop_check.setToolTip(f"{tip}\n{reason or i18n.tr('dev_dop_fallback')}")

    def _apply_mode_constraints(self, mode: OutputMode) -> None:
        """严格模式的强制项：整数通路必勾且锁定；后端不支持时置灰独占。"""
        backend = self._current_backend_key()
        wasapi = backend == "wasapi"
        for button in (self.mode_exclusive, self.mode_strict):
            button.setEnabled(wasapi)
        if not wasapi:
            self._set_capability_hint(i18n.tr("dev_hint_exclusive_wasapi_only"))
        # 严格：要求整数通路（float32 会被 explicit_sample_format 拒绝）
        if mode.explicit_format:
            self.int_pipeline_check.blockSignals(True)
            self.int_pipeline_check.setChecked(True)
            self.int_pipeline_check.blockSignals(False)
            self.int_pipeline_check.setEnabled(False)
            self.int_pipeline_check.setToolTip(i18n.tr("dev_mode_strict_int_hint"))
        else:
            self.int_pipeline_check.setEnabled(True)
            self.int_pipeline_check.setToolTip(
                "整数通路只在「音量旁路 + 无 EQ」时生效；DSP 一开就自动回浮点"
            )

    # ------------------------------------------------------------ 能力矩阵

    def _capability_device(self):
        """面板当前选中的设备（名字 → DeviceInfo；空 = 后端默认）。"""
        try:
            return player_devices.resolve_device(
                str(self.device_combo.currentData() or ""), self._current_backend_key()
            )
        except Exception:  # noqa: BLE001 - 没有设备时不该让设置页打不开
            return None

    def _refresh_capability(self, *, force: bool = False) -> None:
        """零出声探测并渲染能力矩阵（设计 §9.1）。

        ``force=True`` 只在用户点「重新探测」时使用。切模式/换后端**不该**强制
        重探：能力矩阵是「设备 × 采样率 × 三种模式」的全量结果，与当前选中哪种
        模式无关；设备表变化则由 ``ProbeCache`` 的指纹自动整表失效。

        为什么这很重要：一次完整探测是 6 档 × 3 模式 × 若干 dtype 共 44 次
        ``check_output_settings``，在空壳 ASIO 驱动上单次就要 0.2 s，合计约
        **9.4 秒**。原先这里写死 ``refresh=True``，于是每次切模式、每次打开
        设置面板都要白等 9 秒 —— 用户看到的是"点一下卡十秒"，属于真实产品缺陷，
        不只是测试慢。
        """
        device = self._capability_device()
        if device is None:
            self._set_capability_hint(i18n.tr("dev_no_output_device"))
            return
        try:
            capability = player_devices.probe_cache().get(device, refresh=force)
        except Exception as exc:  # noqa: BLE001
            self._set_capability_hint(str(exc))
            return
        # 6 档（含 88.2k/176.4k）：dev22 实测「独占 192k ✓ 但 176.4k ✗」，
        # 所以**逐档如实渲染、绝不按"越高越容易"推断**。
        rates = tuple(getattr(player_devices, "CAPABILITY_RATES", ())) or (
            44100, 48000, 88200, 96000, 176400, 192000,
        )
        self.capability_table.setRowCount(len(rates))
        unlocked: list[int] = []
        for row, rate in enumerate(rates):
            self.capability_table.setItem(
                row, 0, QTableWidgetItem(f"{rate / 1000:g} kHz")
            )
            for column, mode in (
                (1, OutputMode.SHARED),
                (2, OutputMode.EXCLUSIVE),
                (3, OutputMode.EXCLUSIVE_STRICT),
            ):
                ok = capability.supports(rate, mode)
                item = QTableWidgetItem("✓" if ok else "✗")
                item.setTextAlignment(Qt.AlignCenter)
                self.capability_table.setItem(row, column, item)
            if capability.supports(rate, OutputMode.EXCLUSIVE) and not capability.supports(
                rate, OutputMode.SHARED
            ):
                unlocked.append(rate)
        # Q2：把「独占解锁的高采样率」讲出来，但只能限定为本设备实测
        if unlocked:
            rate_text = "/".join(f"{rate / 1000:g}k" for rate in unlocked)
            self._set_capability_hint(
                i18n.tr_format("dev_cap_unlocked", rates=rate_text)
            )
        else:
            self._set_capability_hint(i18n.tr("dev_cap_none_unlocked"))
        # 放在"解锁"提示之后：设备不支持严格时的说明更重要，不能被覆盖掉
        self._apply_capability_to_controls(capability)

    def _show_cached_capability(self) -> None:
        """有缓存就渲染，没有就提示去点「重新探测」——load 阶段不扫设备。"""
        device = self._capability_device()
        if device is None:
            self._set_capability_hint(i18n.tr("dev_no_output_device"))
            return
        cache = player_devices.probe_cache()
        if not cache.has(device):
            self._set_capability_hint(i18n.tr("dev_cap_not_probed"))
            self.capability_table.setRowCount(0)
            return
        capability = cache.get(device)
        self._apply_capability_to_controls(capability)
        rates = tuple(getattr(player_devices, "CAPABILITY_RATES", ())) or (
            44100, 48000, 88200, 96000, 176400, 192000,
        )
        self.capability_table.setRowCount(len(rates))
        for row, rate in enumerate(rates):
            self.capability_table.setItem(row, 0, QTableWidgetItem(f"{rate / 1000:g} kHz"))
            for column, mode in (
                (1, OutputMode.SHARED),
                (2, OutputMode.EXCLUSIVE),
                (3, OutputMode.EXCLUSIVE_STRICT),
            ):
                item = QTableWidgetItem("✓" if capability.supports(rate, mode) else "✗")
                item.setTextAlignment(Qt.AlignCenter)
                self.capability_table.setItem(row, column, item)

    def _apply_capability_to_controls(self, capability) -> None:
        """按**当前设备**的真实能力调整严格项（设计 §9.2 / QA 5 设备矩阵）。

        实测：本机 5 台 WASAPI 设备里只有 Realtek 扬声器支持严格独占，其余全 ✗。
        所以"严格"是**单设备特性**——全 ✗ 时必须置灰并说明，否则用户选了它，
        起播前就被 ``output.prepare()`` 拦下（或 -9997），体验是"功能根本不能用"。
        """
        strict_ok = bool(capability.strict_usable) if capability is not None else True
        self.mode_strict.setEnabled(strict_ok)
        self.mode_strict.setToolTip(
            i18n.tr("dev_mode_strict_hint")
            if strict_ok
            else i18n.tr("dev_strict_unsupported")
        )
        if not strict_ok and self.mode_strict.isChecked():
            # E11：这条说明必须 sticky——先记下，再切模式（切模式会触发
            # _on_output_mode_changed → _refresh_capability → 写能力摘要），
            # 最后统一由 _set_capability_hint 置顶渲染，保证不会被摘要冲掉。
            self._sticky_notice = i18n.tr("dev_strict_auto_downgraded")
            self._auto_downgrading = True
            try:
                self._set_output_mode(OutputMode.EXCLUSIVE)
            finally:
                self._auto_downgrading = False
            self._set_capability_hint("")

    def _update_mode_status(self) -> None:
        """面板顶部常驻一行「当前模式」，让用户随时知道自己选的是什么。"""
        mode = self._current_output_mode()
        label = {
            OutputMode.SHARED: i18n.tr("dev_mode_shared"),
            OutputMode.EXCLUSIVE: i18n.tr("dev_mode_exclusive"),
            OutputMode.EXCLUSIVE_STRICT: i18n.tr("dev_mode_exclusive_strict"),
        }[mode]
        self.mode_status.setText(i18n.tr_format("dev_mode_current", mode=label))

    def _test_device(self) -> None:
        """真开一条 1 s 静音流（唯一允许的真开流探测，用户显式点击才走）。"""
        device = self._capability_device()
        mode = self._current_output_mode()
        if device is None:
            self._set_capability_hint(i18n.tr("dev_no_output_device"))
            return
        self._set_capability_hint(i18n.tr("dev_testing"))
        QApplication.processEvents()  # 让提示先画出来，别让用户以为卡死
        ok, reason, actual = player_devices.backend_available(
            self._current_backend_key(), mode=mode, device=device
        )
        if ok:
            self._set_capability_hint(
                i18n.tr_format("dev_test_ok", rate=actual, mode=mode.value)
            )
        else:
            self._set_capability_hint(
                i18n.tr_format("dev_test_failed", reason=reason)
            )

    def _build_save_bar(self) -> QWidget:
        """底部保存条：修改参数后必须点「保存」才生效，未保存时高亮提示。"""
        bar = QWidget()
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(8)

        self.dirty_label = QLabel("")
        self.dirty_label.setObjectName("warnHint")

        self.revert_btn = QPushButton("还原")
        self.revert_btn.setObjectName("ghost")
        self.revert_btn.setCursor(Qt.PointingHandCursor)
        self.revert_btn.setFixedHeight(34)
        self.revert_btn.setToolTip("放弃本次未保存的修改，恢复为已保存的参数")
        self.revert_btn.clicked.connect(self.revert)

        self.save_btn = QPushButton("保存参数")
        self.save_btn.setObjectName("primary")
        self.save_btn.setCursor(Qt.PointingHandCursor)
        self.save_btn.setFixedHeight(34)
        self.save_btn.setToolTip("把当前参数写入并持久化（Ctrl+S）")
        self.save_btn.clicked.connect(self.save)

        layout.addWidget(self.dirty_label, 1)
        layout.addWidget(self.revert_btn)
        layout.addWidget(self.save_btn)
        return bar

    # ------------------------------------------------------------ 保存 / 还原

    def is_dirty(self) -> bool:
        """面板是否有未保存的修改（供关闭窗口时的确认框判断）。"""
        return self._dirty

    def _set_dirty(self, dirty: bool) -> None:
        """设置脏标记，并同步保存/还原按钮的可用状态与提示文字。

        ``save_btn`` 用内联 ``opacity:0.55`` 表示禁用态而不是 ``setEnabled(False)``
        配合 QSS 伪状态：这个按钮的样式在不同主题下被反复覆盖，内联样式表现稳定。

        两个按钮一起动：只亮「保存」不亮「还原」，用户改坏了想退回原值时
        会发现还原按钮是灰的，只能关掉窗口重开。
        """
        self._dirty = dirty
        self.save_btn.setEnabled(dirty)
        self.revert_btn.setEnabled(dirty)
        self.dirty_label.setText(
            i18n.tr_text("● 有未保存的修改") if dirty else ""
        )
        self.save_btn.setStyleSheet("" if dirty else "opacity:0.55;")

    def save(self) -> None:
        """把面板当前值写入 settings 并持久化。"""
        self.apply_to(self.settings)
        try:
            self.settings.save()
        except OSError as exc:
            self.dirty_label.setText(
                i18n.tr_format("保存失败：{message}", message=str(exc))
            )
            self.dirty_label.setStyleSheet(f"color:{theme.BAD};")
            return
        self._set_dirty(False)
        self.saved.emit()

    def revert(self) -> None:
        """放弃未保存的修改，恢复为已保存的参数。"""
        self.load_from(self.settings)
        self._set_dirty(False)
        # 字体是即时预览的，还原时也要立刻退回已保存的字体
        self.appearancePreviewChanged.emit(*self._appearance_values())

    def mark_saved(self) -> None:
        """外部在 apply_to + save 之后调用，清除「未保存」标记。

        运行按钮（一键全自动等）会在启动前把面板参数写入并保存，
        这时面板的脏标记也应一并清除，避免「明明已保存却仍提示未保存」。
        """
        self._set_dirty(False)

    # ------------------------------------------------------------ 辅助

    @staticmethod
    def _indent(widget: QWidget) -> QWidget:
        """把控件包一层带左内边距的容器，做出视觉缩进。

        包容器而不是给控件设 ``setContentsMargins``：QCheckBox 这类控件的边距
        只影响自身绘制，塞进表单布局后会被布局重新对齐，缩进看不出效果。
        """
        wrapper = QWidget()
        layout = QHBoxLayout(wrapper)
        layout.setContentsMargins(6, 0, 0, 0)
        layout.addWidget(widget)
        return wrapper

    @staticmethod
    def _dim_label(text: str) -> QLabel:
        """构造次要说明文字（统一 objectName=hint，由 QSS 上弱色）。"""
        label = QLabel(text)
        label.setObjectName("hint")
        return label

    def _on_acoustid_key_changed(self) -> None:
        """Key 改动后立刻重算 D0 复选框的可用性，再交给常规脏标记。

        顺序不能反：``_notify`` 会广播 ``settingsChanged``，若先广播再改可用性，
        订阅方读到的是「旧可用性 + 新 key」的中间态。
        """
        self._sync_acoustid_availability()
        self._notify()

    def _sync_acoustid_availability(self) -> None:
        """按 D0 的前置条件刷新复选框可用性与提示。

        两个条件是**且**关系：有 fpcalc 才能算指纹，有 API Key 才能查库。
        缺任一项就置灰，并把 tooltip 换成「具体缺什么、去哪补」—— 只说
        「不可用」等于把问题丢回给用户。
        """
        from ..net import acoustid

        has_tool = acoustid.available()
        # 必须读**输入框当前值**而不是 ``self.settings.acoustid_key``：
        # 用户刚在界面上填了 key、还没点保存时，settings 里仍是旧值，
        # 读 settings 会让复选框一直灰着 —— 用户以为填了没用。
        edit = getattr(self, "acoustid_key_edit", None)
        if edit is not None:
            has_key = bool(edit.text().strip())
        else:
            has_key = bool((getattr(self.settings, "acoustid_key", "") or "").strip())
        enabled = has_tool and has_key
        self.dedup_acoustid_check.setEnabled(enabled)
        if not has_tool:
            tip = i18n.tr("dedup_acoustid_unavailable")
        elif not has_key:
            tip = i18n.tr("dedup_acoustid_no_key")
        else:
            tip = i18n.tr("acoustid_key_hint")
        self.dedup_acoustid_check.setToolTip(tip)
        # 条件不满足时把勾去掉：留着一个不可见的 True 会让下次条件恢复时
        # 突然启用 D0，用户会觉得「我没开过它」。
        if not enabled and self.dedup_acoustid_check.isChecked():
            self.dedup_acoustid_check.setChecked(False)

    def _notify(self, *_) -> None:
        """任意控件变化 → 标脏 + 广播 settingsChanged。

        ``_loading`` 守卫是这里最关键的：``load_from`` 会触发几十个
        ``toggled`` / ``currentIndexChanged``，不拦住的话一打开面板就整片标脏。
        """
        if not self._loading:
            self._set_dirty(True)
            self.settingsChanged.emit()

    def _pick_backup_dir(self) -> None:
        """选择备份目录，选完立刻标脏。"""
        folder = QFileDialog.getExistingDirectory(self, "选择备份目录")
        if folder:
            self.backup_dir_edit.setText(folder)
            self._notify()

    # ------------------------------------------------------------ 数据同步

    def load_from(self, settings: Settings) -> None:
        """把 settings 的值灌进全部控件（只读方向，不写回）。

        整个函数包在 ``_loading = True`` 里：这是唯一能压住几十个控件信号的手段，
        退出时（``finally``）才恢复，中途抛异常也不会把面板永久卡在「载入中」。

        枚举类字段一律 ``findData`` 后 ``max(0, index)``：``findData`` 找不到返回
        ``-1``，直接 ``setCurrentIndex(-1)`` 会把下拉框清空，用户看到的是空白项。

        ``online_check``（总开关）由 ``online_enabled and not offline_mode`` 合成：
        两个字段在 Settings 里是分开存的（离线模式是运行时覆盖），
        但界面上只有一个复选框，必须在这里做合成、在 ``apply_to`` 里做拆解。
        """
        self._loading = True
        try:
            index = self.conflict_combo.findData(settings.conflict())
            self.conflict_combo.setCurrentIndex(max(0, index))
            self.cue_check.setChecked(settings.fill_album_from_cue)
            self.threshold_spin.setValue(float(settings.match_threshold or 0.62))

            self.online_check.setChecked(settings.online_enabled and not settings.offline_mode)
            self.mb_check.setChecked(settings.use_musicbrainz)
            self.caa_check.setChecked(settings.use_coverart)
            self.lrclib_check.setChecked(settings.use_lrclib)
            self.itunes_check.setChecked(settings.use_itunes)
            self.netmusic_check.setChecked(settings.use_netmusic)
            self.qqmusic_check.setChecked(settings.use_qqmusic)
            self.local_lyrics_check.setChecked(settings.use_local_lyrics)
            self.concurrency_spin.setValue(max(1, settings.concurrency))
            self.timeout_spin.setValue(settings.request_timeout)
            self.proxy_edit.setText(settings.http_proxy)

            idx = self.lyrics_combo.findData(settings.lyrics_mode_enum())
            self.lyrics_combo.setCurrentIndex(max(0, idx))
            self.clean_lyrics_check.setChecked(settings.clean_lyrics)

            self.backup_check.setChecked(settings.backup_enabled)
            self.backup_dir_edit.setText(settings.backup_root)
            self.compat_check.setChecked(settings.compat_mode)

            self.watermark_check.setChecked(settings.watermark_enabled)
            self.strip_number_check.setChecked(settings.strip_track_numbers)
            self.clean_title_check.setChecked(settings.clean_title_watermark)
            self.clear_comment_check.setChecked(settings.clear_comment)
            self.unify_script_check.setChecked(settings.unify_artist_script)
            self.words_edit.setPlainText("\n".join(settings.custom_words))

            self.rename_check.setChecked(settings.rename_enabled)
            self.template_edit.setText(settings.rename_template)

            self.recursive_check.setChecked(settings.recursive_scan)
            self.min_duration_spin.setValue(int(settings.min_duration_sec))
            self.split_format_combo.setCurrentIndex(
                max(0, self.split_format_combo.findData(settings.cue_split_format or "flac"))
            )
            self.trim_pregap_check.setChecked(settings.cue_split_trim_pregap)
            # ---- 一键去重：阈值按数值反查档位（手改 config.json 的 0.90 落到「宽松」）----
            threshold = float(getattr(settings, "dedup_similarity_threshold", 0.92) or 0.92)
            nearest = min(
                range(self.dedup_preset_combo.count()),
                key=lambda i: abs(
                    float(self.dedup_preset_combo.itemData(i) or 0.0) - threshold
                ),
            )
            self.dedup_preset_combo.setCurrentIndex(max(0, nearest))
            rule = str(getattr(settings, "dedup_keep_rule", "quality") or "quality")
            self.dedup_keep_combo.setCurrentIndex(
                max(0, self.dedup_keep_combo.findData(rule))
            )
            self.dedup_cross_format_check.setChecked(
                bool(getattr(settings, "dedup_cross_format", True))
            )
            self.dedup_suspect_check.setChecked(
                bool(getattr(settings, "dedup_include_suspect", False))
            )
            self.dedup_acoustid_check.setChecked(
                bool(getattr(settings, "dedup_include_acoustid", False))
            )
            self.acoustid_key_edit.setText(str(getattr(settings, "acoustid_key", "") or ""))
            self._sync_acoustid_availability()
            for _group in self._SOURCE_GROUPS:
                self._load_source_group(_group, settings)
            self.dedup_segments_spin.setValue(
                int(getattr(settings, "dedup_fingerprint_segments", 3) or 3)
            )
            self.dedup_seg_seconds_spin.setValue(
                int(getattr(settings, "dedup_fingerprint_seconds", 20) or 20)
            )
            self.suspect_check.setChecked(settings.cleanup_include_suspect)
            self.cover_check.setChecked(settings.ensure_folder_cover)

            close_action = str(getattr(settings, "ui_close_action", "tray") or "tray")
            self.close_action_combo.setCurrentIndex(
                max(0, self.close_action_combo.findData(close_action))
            )

            self.ui_font_combo.setCurrentIndex(
                max(0, self.ui_font_combo.findData(settings.ui_font))
            )
            self.mono_font_combo.setCurrentIndex(
                max(0, self.mono_font_combo.findData(settings.mono_font))
            )
            self.font_scale_combo.setCurrentIndex(
                max(0, self.font_scale_combo.findData(float(settings.font_scale or 1.0)))
            )

            # ---- 播放页 ----
            backend = str(getattr(settings, "playback_output_backend", "mme") or "mme")
            self.backend_combo.setCurrentIndex(
                max(0, self.backend_combo.findData(backend))
            )
            self.backend_hint.setText(i18n.tr(f"dev_hint_{self._current_backend_key()}"))
            device = str(getattr(settings, "playback_device", "") or "")
            index = self.device_combo.findData(device)
            self.device_combo.setCurrentIndex(index if index >= 0 else 0)
            # 三值模式：以 playback_output_mode 为准，旧布尔只作镜像兜底
            mode = OutputMode(
                str(getattr(settings, "playback_output_mode", "shared") or "shared")
            ) if str(getattr(settings, "playback_output_mode", "shared")) in {
                item.value for item in OutputMode
            } else OutputMode.SHARED
            if mode is OutputMode.SHARED and bool(
                getattr(settings, "playback_exclusive", False)
            ):
                mode = OutputMode.EXCLUSIVE
            self._set_output_mode(mode)
            self.exclusive_check.blockSignals(True)
            self.exclusive_check.setChecked(mode.is_exclusive)
            self.exclusive_check.blockSignals(False)
            self.exclusive_hint.setVisible(mode.is_exclusive)
            fallback = str(getattr(settings, "playback_exclusive_fallback", "auto") or "auto")
            index = self.fallback_combo.findData(fallback)
            self.fallback_combo.setCurrentIndex(index if index >= 0 else 0)
            self.release_on_pause_check.setChecked(
                bool(getattr(settings, "playback_release_on_pause", True))
            )
            # ASIO 下三档模式整行隐藏（说明行取代它）；这里只处理可见性，
            # 不擅自改写用户存的模式（后端是 ASIO 时才钉独占，见 _apply_asio_state）
            self._apply_asio_state()
            # 载入时**不**擅自改动用户存的模式（哪怕后端是 MME）：只把不可用的
            # 选项置灰。真正"会失败的模式"（严格的设备不支持）在能力探测后处理；
            # 用户主动切换后端时才会退回共享（见 _on_backend_changed）。
            self._apply_mode_constraints(mode)
            self._update_mode_status()
            self.capability_box.setVisible(mode.is_exclusive)
            # 跨会话复用上次的能力矩阵（指纹不符会自动忽略）
            player_devices.probe_cache().load_dict(
                getattr(settings, "playback_device_probe_cache", {}) or {}
            )
            self._show_cached_capability()
            self.auto_lyrics_check.setChecked(
                bool(getattr(settings, "playback_auto_lyrics", True))
            )
            self.follow_rate_check.setChecked(
                bool(getattr(settings, "playback_follow_source_rate", True))
            )
            self.buffer_spin.setValue(
                max(
                    self.buffer_spin.minimum(),
                    min(
                        self.buffer_spin.maximum(),
                        int(getattr(settings, "playback_buffer_ms", 80) or 80),
                    ),
                )
            )
            self.dsd_rate_combo.setCurrentIndex(
                max(
                    0,
                    self.dsd_rate_combo.findData(
                        int(getattr(settings, "playback_dsd_pcm_rate", 176400) or 176400)
                    ),
                )
            )
            self.int_pipeline_check.setChecked(
                bool(getattr(settings, "playback_int_pipeline", False))
            )
            self.dop_check.setChecked(bool(getattr(settings, "playback_dsd_dop", True)))
            self.restore_session_check.setChecked(
                bool(getattr(settings, "playback_restore_session", True))
            )
            self.autoload_check.setChecked(bool(getattr(settings, "library_autoload", True)))
            self.recent_sort_check.setChecked(
                bool(getattr(settings, "library_recent_sort", True))
            )
        finally:
            self._loading = False
        # 载入后必须问一次 DoP 能力：dop_check 初始是 setEnabled(False)，
        # 没人点亮就等于开关永远灰着（v1.8.1 曾整版如此）。
        self.dopCapabilityRefreshRequested.emit()

    def apply_to(self, settings: Settings) -> Settings:
        # ConflictMode / LyricsMode 是 str 枚举，经 Qt userData 往返后退化为字符串
        """把面板当前值写回 settings（不落盘），返回同一个 settings 对象。

        ``ConflictMode`` / ``LyricsMode`` 是 str 枚举，经 Qt userData 往返后会
        退化成普通字符串，所以这里统一 ``str(...)`` 再赋值，不做 ``isinstance`` 判断。

        ``online_enabled`` 与 ``offline_mode`` 必须**同时**写：它们是一对镜像，
        只写一个会出现「联网开着但离线模式也开着」，引擎侧读哪个字段决定行为，
        两处不一致就是随机失败。

        ``rename_template`` 留空时回落到 ``DEFAULT_TEMPLATE``：空模板会让重命名
        把所有文件改成空名（脚本层会拦，但拦下来等于功能不可用）。

        ``playback_strict_require_int`` 直接写 True 不读控件：严格独占按设计
        **必须**走整数通路，这不是用户可选项（见独占输出设计文档 §4.1）。

        ``playback_device_probe_cache`` 每次保存都刷新：探测结果是有时效的
        （换驱动、插拔设备后失效），存下来只是让下次启动少探一次，
        不能当成永久真相。
        """
        settings.conflict_mode = str(self.conflict_combo.currentData())
        settings.fill_album_from_cue = self.cue_check.isChecked()
        settings.match_threshold = float(self.threshold_spin.value())

        settings.online_enabled = self.online_check.isChecked()
        settings.offline_mode = not self.online_check.isChecked()
        settings.use_musicbrainz = self.mb_check.isChecked()
        settings.use_coverart = self.caa_check.isChecked()
        settings.use_lrclib = self.lrclib_check.isChecked()
        settings.use_itunes = self.itunes_check.isChecked()
        settings.use_netmusic = self.netmusic_check.isChecked()
        settings.use_qqmusic = self.qqmusic_check.isChecked()
        settings.use_local_lyrics = self.local_lyrics_check.isChecked()
        settings.concurrency = self.concurrency_spin.value()
        settings.request_timeout = float(self.timeout_spin.value())
        settings.http_proxy = self.proxy_edit.text().strip()

        settings.lyrics_mode = str(self.lyrics_combo.currentData())
        settings.clean_lyrics = self.clean_lyrics_check.isChecked()

        settings.backup_enabled = self.backup_check.isChecked()
        settings.backup_root = self.backup_dir_edit.text().strip()
        settings.compat_mode = self.compat_check.isChecked()

        settings.watermark_enabled = self.watermark_check.isChecked()
        settings.strip_track_numbers = self.strip_number_check.isChecked()
        settings.clean_title_watermark = self.clean_title_check.isChecked()
        settings.clear_comment = self.clear_comment_check.isChecked()
        settings.unify_artist_script = self.unify_script_check.isChecked()
        settings.custom_words = [
            line.strip() for line in self.words_edit.toPlainText().splitlines() if line.strip()
        ]

        settings.rename_enabled = self.rename_check.isChecked()
        settings.rename_template = self.template_edit.text().strip() or DEFAULT_TEMPLATE

        settings.recursive_scan = self.recursive_check.isChecked()
        settings.min_duration_sec = float(self.min_duration_spin.value())
        settings.cue_split_format = str(self.split_format_combo.currentData() or "flac")
        settings.cue_split_trim_pregap = self.trim_pregap_check.isChecked()

        # ---- 一键去重 ----
        settings.dedup_similarity_threshold = float(
            self.dedup_preset_combo.currentData() or 0.92
        )
        settings.dedup_keep_rule = str(self.dedup_keep_combo.currentData() or "quality")
        settings.dedup_cross_format = self.dedup_cross_format_check.isChecked()
        settings.dedup_include_suspect = self.dedup_suspect_check.isChecked()
        settings.dedup_include_acoustid = self.dedup_acoustid_check.isChecked()
        settings.acoustid_key = self.acoustid_key_edit.text().strip()
        for _group in self._SOURCE_GROUPS:
            self._save_source_group(_group, settings)
        settings.dedup_fingerprint_segments = int(self.dedup_segments_spin.value())
        settings.dedup_fingerprint_seconds = int(self.dedup_seg_seconds_spin.value())

        settings.cleanup_include_suspect = self.suspect_check.isChecked()
        settings.ensure_folder_cover = self.cover_check.isChecked()

        settings.ui_close_action = str(self.close_action_combo.currentData() or "tray")

        settings.ui_font, settings.mono_font, settings.font_scale = self._appearance_values()

        # ---- 播放页（字段名必须与 core.config.Settings 的 playback_* 严格对应）----
        settings.playback_output_backend = self._current_backend_key()
        settings.playback_device = str(self.device_combo.currentData() or "")
        mode = self._current_output_mode()
        settings.playback_output_mode = mode.value
        # 布尔镜像：面板永远同时写两个字段，避免「设了模式但旧字段还在说独占」
        settings.playback_exclusive = mode.is_exclusive
        settings.playback_exclusive_fallback = str(
            self.fallback_combo.currentData() or "auto"
        )
        settings.playback_release_on_pause = self.release_on_pause_check.isChecked()
        settings.playback_strict_require_int = True
        settings.playback_device_probe_cache = player_devices.probe_cache().to_dict()
        settings.playback_auto_lyrics = self.auto_lyrics_check.isChecked()
        settings.playback_follow_source_rate = self.follow_rate_check.isChecked()
        settings.playback_buffer_ms = int(self.buffer_spin.value())
        settings.playback_dsd_pcm_rate = int(
            self.dsd_rate_combo.currentData() or 176400
        )
        settings.playback_int_pipeline = self.int_pipeline_check.isChecked()
        settings.playback_dsd_dop = self.dop_check.isChecked()
        settings.playback_restore_session = self.restore_session_check.isChecked()

        # ---- 曲库 ----
        settings.library_autoload = self.autoload_check.isChecked()
        settings.library_recent_sort = self.recent_sort_check.isChecked()
        return settings


class _WheelGuard(QObject):
    """滚轮 → 外层滚动条 的事件过滤器（安装见 ``SettingsPanel._install_wheel_guard``）。

    拦下 QComboBox / QAbstractSpinBox / QSlider / QTableWidget 的 Wheel 事件，
    按滚轮方向去拨**所属 QScrollArea** 的垂直滚动条。控件照常可以点开下拉、
    拖动滑块、键盘步进——只是不再被"路过"的滚轮误改值。
    """

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt 命名
        """拦下滚轮事件并转成外层滚动条的滚动。

        返回 ``True`` 表示事件已消费 —— 控件自身的滚轮行为因此不会发生。
        这是「滚轮只滚面板」的实现要点：不是禁用控件的滚轮能力，而是把它
        重定向，控件照常可以点开下拉、拖滑块、键盘步进。

        ``_scroll_area_for`` 返回 ``None`` 时**不消费**事件（``return False``）：
        有些控件根本不在滚动区里（例如弹出后的下拉列表），此时应当让它
        按默认行为处理，否则滚轮会彻底失灵。

        一格滚轮按页高 1/8、最少 24 px：跟浏览器手感接近，也不会一格翻过整页。
        """
        from PySide6.QtCore import QEvent

        if event.type() == QEvent.Type.Wheel:
            area = self._scroll_area_for(obj)
            if area is not None:
                bar = area.verticalScrollBar()
                delta = event.angleDelta().y()
                if delta:
                    # 一格滚轮（120）走 1/8 页高，最少 24 px：跟浏览器/列表的
                    # 手感接近，也不会一格翻过整页
                    step = max(24, bar.pageStep() // 8)
                    bar.setValue(bar.value() - int(delta / 120) * step)
                return True
        return False

    @staticmethod
    def _scroll_area_for(widget):
        """向上遍历父链，找到控件所属的 ``QScrollArea``。

        沿父链找而不是在安装时就记住：参数面板的层级是动态搭出来的，
        控件可能在安装过滤器之后才被 ``addWidget`` 进滚动区，此时父链还没接上。
        """
        parent = widget.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea):
                return parent
            parent = parent.parentWidget()
        return None
